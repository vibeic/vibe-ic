import json
from pathlib import Path

import pytest

import clock_target_provenance
import l8_doc_clock_freq_synth as clock_freq
import phase1_doc_one_shot_runner as producer


def _timing(project, text):
    path = producer.gen_l8_timing_waveform(project, {"spec.md": text}).path
    return json.loads(path.read_text())


def test_same_domain_conflict_preserves_both_rates(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "phase1_clock_conflict.md"
    l8 = _timing(tmp_path, fixture.read_text())
    domain, = [row for row in l8["declared_clock_domains"] if row["name"] == "core_clk"]
    claims = domain["source_conflicts"]
    assert len(claims) == 2
    assert {row["freq_mhz"] for row in claims} == {20, 40}
    assert domain["source_conflict"] and domain["freq_mhz"] is None
    assert not domain.get("period_ns")


def test_conflicted_domain_does_not_turn_another_clock_into_the_global_target(tmp_path, monkeypatch):
    text = """# Timing

## Clock domains

| Domain | Frequency |
| --- | --- |
| fabric_clk | 3 MHz |
| FABRIC_CLK | 9 MHz |
| link_clk | 7 MHz |
"""
    l8 = _timing(tmp_path, text)
    assert any(row.get("source_conflict") for row in l8["declared_clock_domains"])
    assert any(row.get("freq_mhz") == 7 for row in l8["declared_clock_domains"])

    candidate = clock_target_provenance.resolve(tmp_path)
    monkeypatch.setattr(producer, "_apply_declared_timing_rows", lambda *args: None)
    _timing(tmp_path, text)
    assert candidate == clock_target_provenance.resolve(tmp_path)


def test_carries_all_named_clock_cdc_and_event_rows(tmp_path):
    l8 = _timing(tmp_path, """# Serial peripheral

## Clock domains

| Domain | Frequency | Source |
|---|---|---|
| clk_sys | 12 MHz | crystal on XTAL_IN |
| clk_spi | up to 8 MHz | host SCLK pad |
| clk_strobe | 750 kHz | clk_sys divided by 16 |

## Clock crossings

| Signal | From domain | To domain | Method |
|---|---|---|---|
| cmd_valid | clk_spi | clk_sys | two-flop synchroniser |

## Strobe step timing

| Event | Tick | Signal | Set by |
|---|---|---|---|
| latch_pulse | 4 | LATCH_N | LINE_LEN |
| strobe_on | 16 | STROBE_N | HEAT_CTRL |
""")
    clocks = {row["name"]: row for row in l8["declared_clock_domains"]}
    assert clocks["clk_sys"]["freq_mhz"] == 12
    assert clocks["clk_spi"]["freq_high_mhz"] == 8
    assert clocks["clk_spi"]["freq_mhz"] is None
    assert clocks["clk_strobe"]["freq_mhz"] == 0.75
    crossing, = l8["clock_domain_crossings"]
    assert (crossing["signal"], crossing["from_domain"], crossing["to_domain"]) == (
        "cmd_valid", "clk_spi", "clk_sys")
    assert [(x["name"], x["tick"]) for x in l8["timing_events"]] == [
        ("latch_pulse", 4), ("strobe_on", 16)]


def test_excluded_rows_do_not_create_clock_crossing_or_timing_event():
    clocks, crossings, events = producer._declared_timing_rows({"spec.md": """
| Domain | Frequency | Status |
|---|---|---|
| core_clk | 20 MHz | selected |
| debug_clk | 30 MHz | Do not implement |
| test_clk | 40 MHz | Reserved |

| Signal | From domain | To domain | Method |
|---|---|---|---|
| diag | slow | fast | do not synchronize |

| Event | Tick | Signal | Register | Condition |
|---|---|---|---|---|
| pulse | 3 | irq | CTRL | must not trigger |
"""})
    assert [row["name"] for row, _, _ in clocks] == ["core_clk"]
    assert crossings == events == []


@pytest.mark.parametrize("text", [
    "The clock frequency is 20 MHz.",
    "The debug clock must never be 40 MHz.",
    "core_clk runs up to 30 MHz.",
    "The test clock is reserved.",
    "Synchronize cmd_valid using a two-flop synchronizer.",
    "Do not synchronize diagnostics.",
    "Enable irq at tick 3.",
    "The signal should not transition on tick 4.",
    "CTRL selects the 8 MHz clock source.",
    "Use the nominal 12 MHz oscillator.",
])
def test_prose_creates_no_new_typed_timing_rows(text):
    assert producer._declared_timing_rows({"spec.md": "# Timing notes\n\n" + text}) == ([], [], [])


@pytest.mark.parametrize("table", [
    "| Domain | Frequency |\n|---|---|\n| Reserved | 30 MHz |",
    "| Domain | Frequency |\n|---|---|\n| NC | 30 MHz |",
    "| Domain | Frequency |\n|---|---|\n| clk | 2 cycles |",
    "| Domain | Frequency |\n|---|---|\n| clk | not 30 MHz |",
    "| Domain | Frequency |\n|---|---|\n| `clk | 30 MHz` |",
    "| Domain | Frequency | Status |\n|---|---|---|\n| clk | 30 MHz | Disabled |",
    "| Signal | From domain | To domain | Method |\n|---|---|---|---|\n| data | old clk | new_clk | handshake |",
    "| Signal | From domain | To domain | Method |\n|---|---|---|---|\n| data | old_clk | new_clk | no handshake |",
    "| Event | Tick | Signal | Register |\n|---|---|---|---|\n| irq | 3 ms | line | CTRL |",
    "| Event | Tick | Signal | Register |\n|---|---|---|---|\n| irq | 3 | not supplied | CTRL |",
    "| Event | Tick | Signal | Register |\n|---|---|---|---|\n| irq | 3 | line | reserved |",
])
def test_clock_and_event_columns_use_closed_grammar(table):
    assert producer._declared_timing_rows({"spec.md": "# Timing\n\n" + table}) == ([], [], [])


@pytest.mark.parametrize("rates", ["| core_clk | up to 40 MHz |",
                                   "| core_clk | 20 MHz |\n| core_clk | 40 MHz |"])
def test_document_frequency_fill_cannot_resolve_ceiling_or_conflict(tmp_path, rates):
    text = "# Timing\n\n| Domain | Frequency |\n|---|---|\n" + rates
    project = tmp_path
    l8 = _timing(project, text)
    clock_freq._apply(project, {"bindings": [{
        "clock": "core_clk", "freq_hz": 40_000_000, "freq_mhz": 40,
        "period_ns": 25, "physical_target_status": "DECLARED", "file": "spec.md",
        "line": 5, "matched_text": "40 MHz", "row": rates,
    }]})
    updated = json.loads((project / "phase1/generated_docs/L8_RTL_CONSTANTS.json").read_text())
    assert updated["declared_clock_domains"] == l8["declared_clock_domains"]


def test_timing_columns_normalize_complete_code_spans_and_keep_source_text():
    clocks, crossings, events = producer._declared_timing_rows({"spec.md": """
| Domain | Frequency | Source | Status |
|---|---|---|---|
| ` clk_ok ` | ` 12 MHz ` | **crystal oscillator** | required |
| clk_bad | 20 MHz | main oscillator | `reserved |

| Event | Tick | Signal | Register | Condition |
|---|---|---|---|---|
| pulse | 3 | irq | CTRL | `must not trigger |
"""})
    (clock, _, _), = clocks
    assert clock["name"] == "clk_ok" and clock["freq_mhz"] == 12
    assert clock["source_text"] == "**crystal oscillator**"
    assert crossings == events == []


def test_markup_in_frequency_cell_creates_no_typed_rate():
    clocks, _, _ = producer._declared_timing_rows({"spec.md": """
| Domain | Frequency |
|---|---|
| clk | 12 MHz _nominal_ |
"""})
    assert clocks == []


@pytest.mark.parametrize(("name", "expected"), [
    ("_X_", []), ("*X*", []), ("__X__", []), ("~X~", []), ("_X", []),
    ("X_Y", ["X_Y"]), ("X_Y[3:0]", []),
    ("X__Y__Z", ["X__Y__Z"]),
])
def test_timing_table_names_use_identifier_grammar(name, expected):
    clocks, crossings, events = producer._declared_timing_rows({"spec.md": f"""
| Domain | Frequency |
|---|---|
| {name} | 30 MHz |

| Signal | From domain | To domain | Method |
|---|---|---|---|
| data | {name} | fast | handshake |

| Event | Tick | Signal | Register |
|---|---|---|---|
| {name} | 3 | irq | CTRL |
"""})
    assert [row["name"] for row, _, _ in clocks] == expected
    assert [row["from_domain"] for row in crossings] == expected
    assert [row["name"] for row in events] == expected


@pytest.mark.parametrize("table", [
    "| Domain | Frequency |\n|---|---|\n| fabric_clk[5:2] | 3 MHz |",
    "| Signal | From domain | To domain | Method |\n|---|---|---|---|\n"
    "| sample[4] | fabric_clk | link_clk | async fifo |",
    "| Event | Tick | Signal | Register |\n|---|---|---|---|\n"
    "| launch | 2 | valid[5:0] | CONFIG |",
])
def test_range_suffix_is_not_a_timing_name(table):
    assert producer._declared_timing_rows({"spec.md": table}) == ([], [], [])


@pytest.mark.parametrize(("prefix", "separator", "suffix"), [
    ("<!--\n", "|---|---|---|---|", "\n-->"),
    ("", "|---|---|", ""),
    ("```markdown\n", "|---|---|---|---|", "\n```"),
    ("````markdown\n```\n", "|---|---|---|---|", "\n````"),
    ("~~~~md\n~~~~still literal\n", "|---|---|---|---|", "\n~~~~"),
    ("<pre>\n", "|---|---|---|---|", "\n</pre>"),
    ("", "|===|===|===|===|", ""),
])
def test_crossing_requires_a_visible_well_formed_table(prefix, separator, suffix):
    table = (f"{prefix}| Signal | From domain | To domain | Method |\n"
             f"{separator}\n| valid | fast_clk | slow_clk | async fifo |{suffix}")
    assert producer._declared_timing_rows({"spec.md": table}) == ([], [], [])


@pytest.mark.parametrize(("header", "separator", "rows", "rates"), [
    ("Domain | Frequency", "--- | ---", "| fabric_clk | 3 MHz |\n| FABRIC_CLK | 9 MHz |", {3, 9}),
    ("Domain | Frequency | Freq", "--- | --- | ---", "| fabric_clk | 4 MHz | 9 MHz |", {4, 9}),
    ("Domain | Frequency | Frequency", "--- | --- | ---", "| fabric_clk | 4 MHz | 9 MHz |", {4, 9}),
])
def test_clock_conflict_is_preserved_in_l8_and_l9(tmp_path, header, separator, rows, rates):
    text = f"## Clock domains\n\n| {header} |\n| {separator} |\n{rows}\n"
    l8 = _timing(tmp_path, text)
    l9_path = producer._write_l_doc(
        tmp_path, "L9_INTEGRATION_SPEC", {"clock_domains": [
            {"name": "fabric_clk", "freq_mhz": min(rates)},
        ]}, {}).path
    producer._post_emit_mirror_clock_resets_to_l9_v1_6_311(tmp_path)
    l9 = json.loads(l9_path.read_text())
    for document in (l8, l9):
        record, = [row for row in document["declared_clock_domains"]
                   if row["name"].lower() == "fabric_clk"]
        assert record["source_conflict"] is True
        assert record["freq_mhz"] is None and not record.get("period_ns")
        assert {claim["freq_mhz"] for claim in record["source_conflicts"]} == rates
        assert all(claim["evidence"]["matched_substring"] for claim in record["source_conflicts"])


@pytest.mark.parametrize("qualifier", ["Condition", "Mode", "Notes"])
def test_qualified_clock_does_not_supply_an_operating_rate(tmp_path, qualifier):
    text = (f"## Clock domains\n\n| Domain | Frequency | {qualifier} |\n"
            "|---|---|---|\n| fabric_clk | 4 MHz | Only in standby |")
    assert producer._declared_timing_rows({"spec.md": text}) == ([], [], [])
    l8 = _timing(tmp_path, text)
    assert not l8.get("clock_mhz")
    assert all(row["name"] != "fabric_clk" for row in l8["clock_domains"])


def test_long_timing_numbers_have_no_parser_digit_cap():
    text = """| Domain | Frequency |
|---|---|
| fabric_clk | 1.123456789012345 MHz |

| Event | Tick | Signal | Register |
|---|---|---|---|
| launch | 1000000000 | valid | CONFIG |
"""
    clocks, _, events = producer._declared_timing_rows({"spec.md": text})
    assert clocks[0][0]["freq_mhz"] == 1.123456789012345
    assert events[0]["tick"] == 1000000000
    huge = "9" * 5000
    assert producer._declared_timing_rows(
        {"spec.md": text.replace("1.123456789012345", huge).replace("1000000000", huge)}
    ) == ([], [], [])


@pytest.mark.parametrize("header, row", [
    ("Domain | Frequency | Applies when", "sensor_clk | 5 MHz | Factory test only"),
    ("Domain | Frequency | Condition", "sensor_clk | 5 MHz |"),
    ("Domain | Frequency | Freq", "sensor_clk | _7 MHz_ | gibberish"),
    ("Domain | Frequency | Freq", "sensor_clk | 7 MHz | gibberish"),
    ("Signal | From domain | To domain | Method | Remarks", "valid | a | b | handshake |"),
    ("Event | Tick | Signal | Register | Mode", "launch | 2 | valid | CONFIG |"),
])
def test_invalid_timing_header_or_cell_refuses_the_whole_row(header, row):
    columns = header.count("|") + 1
    separator = "|".join(["---"] * columns)
    text = f"## Timing\n\n| {header} |\n|{separator}|\n| {row} |\n"
    assert producer._declared_timing_rows({"spec.md": text}) == ([], [], [])


@pytest.mark.parametrize("indent", ["    ", "\t"])
def test_indented_code_is_not_a_timing_table(indent):
    table = ["| Signal | From domain | To domain | Method |", "|---|---|---|---|",
             "| queue_ready | core_clk | wire_clk | handshake |"]
    text = "## Clock domains\n\n" + "\n".join(indent + row for row in table)
    assert producer._declared_timing_rows({"spec.md": text}) == ([], [], [])


@pytest.mark.parametrize("name", ["other_clk", "sys_clk"])
def test_named_table_clock_keeps_main_sdc_values(tmp_path, name):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "timing.sdc").write_text(
        "create_clock -name sys_clk -period 40.0 [get_ports sys_clk]\n")
    text = f"## Clock domains\n\n| Domain | Frequency |\n|---|---|\n| {name} | 10 MHz |\n"
    l8_path = producer.gen_l8_timing_waveform(tmp_path, {"spec.md": text}).path
    l9_path = producer._write_l_doc(tmp_path, "L9_INTEGRATION_SPEC", {
        "top_ports": [{"name": "sys_clk", "direction": "input", "width": 1}],
    }, {}).path
    producer._post_emit_sdc_constraints(tmp_path)
    producer._post_emit_mirror_clock_resets_to_l9_v1_6_311(tmp_path)
    for path in (l8_path, l9_path):
        value = json.loads(path.read_text())
        assert any(row.get("period_ns") == 40 for row in value["clock_domains"])
        record, = value["declared_clock_domains"]
        assert record["name"] == name
        if name == "sys_clk":
            assert {row["freq_mhz"] for row in record["source_conflicts"]} == {10, 25}
        else:
            assert record["freq_mhz"] == 10
            assert not record.get("source_conflict")
        assert value.get("clock_mhz") != 10


@pytest.mark.parametrize("rate,period,conflict", [
    ("24.9 MHz", "40.0", True),
    ("25 MHz", "40.0", False),
    ("0.025 GHz", "40.0", False),
    ("25 MHz", "40.0000000000000001", True),
    ("80 MHz", "12.5", False),
    ("25000 kHz", "40", False),
])
def test_same_name_sdc_compares_explicit_rates_exactly(tmp_path, rate, period, conflict):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "timing.sdc").write_text(
        f"set clk_period {period}\ncreate_clock -name sys_clk -period $clk_period [get_ports sys_clk]\n")
    text = f"| Domain | Frequency |\n|---|---|\n| sys_clk | {rate} |\n"
    document = _timing(tmp_path, text)
    record, = document["declared_clock_domains"]
    assert record.get("source_conflict", False) == conflict
    if conflict:
        assert record["freq_mhz"] is None
        assert record["source_conflicts"][-1]["period_text"] == period


def test_named_rate_rejects_leading_zero(tmp_path):
    doc = "| Domain | Frequency |\n|---|---|\n| trim_clk | 025 MHz |\n"
    assert not _timing(tmp_path, doc).get("declared_clock_domains")


@pytest.mark.parametrize("rate,conflict", [(18, False), (20, False), (21, True)])
@pytest.mark.parametrize("bound_first", [False, True])
def test_named_rate_and_upper_bound_are_distinct(tmp_path, rate, conflict, bound_first):
    rows = [f"| trim_clk | {rate} MHz |", "| TRIM_CLK | at most 20 MHz |"]
    if bound_first:
        rows.reverse()
    doc = "| Domain | Frequency |\n|---|---|\n" + "\n".join(rows)
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert clock.get("source_conflict", False) == conflict
    if conflict:
        assert {row["frequency_text"] for row in clock["source_conflicts"]} == {
            f"{rate} MHz", "at most 20 MHz"}
    else:
        assert clock["freq_mhz"] == rate
        assert clock["freq_high_mhz"] == 20
        assert clock["frequency_limit_evidence"]["matched_substring"] == (
            "| TRIM_CLK | at most 20 MHz |")


@pytest.mark.parametrize("name,conflict", [
    ("sys_clk.alt", False), ("{sys_clk.alt}", False),
    ('"sys_clk.alt"', False), ("sys_clk", True),
    ("{sys_clk}", True), ('"sys_clk"', True),
])
@pytest.mark.parametrize("continued", [False, True])
def test_named_clock_uses_full_sdc_name_on_continued_command(tmp_path, name, conflict, continued):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    separator = " " + chr(92) + "\n    " if continued else " "
    (constraints / "timing.sdc").write_text(
        f"# Clock source\ncreate_clock -name {name}{separator}-period 40.0 [get_ports sys_clk]\n")
    doc = "| Domain | Frequency |\n|---|---|\n| sys_clk | 24.9 MHz |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert clock.get("source_conflict", False) == conflict
    if conflict:
        assert clock["source_conflicts"][-1]["evidence"]["line"] == 2
        assert clock["source_conflicts"][-1]["freq_mhz"] == 25


def test_later_equal_frequency_columns_still_conflict(tmp_path):
    doc = """| Clock Domain | Frequency |
| --- | --- |
| core_clk | 20 MHz |

| Clock Domain | Frequency | Freq |
| --- | --- | --- |
| core_clk | 20 MHz | 20 MHz |
"""
    result = _timing(tmp_path, doc)
    clock, = result["declared_clock_domains"]
    assert clock["source_conflict"]
    assert [row["evidence"]["line"] for row in clock["source_conflicts"]] == [3, 7, 7]


def test_competing_clock_domain_columns_keep_both_sources(tmp_path):
    result = _timing(tmp_path, """| Domain | Clock name | Frequency |
| --- | --- | --- |
| core_clk | io_clk | 20 MHz |
""")
    clock, = result["declared_clock_domains"]
    assert clock["name"] is None
    assert clock["source_conflict"] and clock["freq_mhz"] is None
    claim, = clock["source_conflicts"]
    assert claim["competing_cells"]["domain"] == [
        ["domain", "core_clk"], ["clock name", "io_clk"]]


def test_crossing_competing_columns_leave_no_selected_method(tmp_path):
    result = _timing(tmp_path, """| Signal | From domain | To domain | Method | Synchronizer |
| --- | --- | --- | --- | --- |
| data | core_clk | io_clk | handshake | handshake |
| ready | core_clk | io_clk | handshake | not specified |
| ready | core_clk | io_clk | handshake | async fifo |
""")
    crossings = {row["signal"]: row for row in result["clock_domain_crossings"]}
    for row in crossings.values():
        assert row["source_conflict"] and "method" not in row
        claim, = row["source_conflicts"]
        assert len(claim["competing_cells"]["method"]) == 2
    assert crossings["ready"]["source_conflicts"][0]["evidence"]["line"] == 5


def test_disagreeing_crossings_and_timing_events_keep_all_sources(tmp_path):
    specs = {
        "a.md": """| Signal | From domain | To domain | Method |
| --- | --- | --- | --- |
| data | core_clk | io_clk | handshake |

| Event | Tick | Signal | Register |
| --- | --- | --- | --- |
| launch | 2 | data | CTRL |
""",
        "b.md": """| Signal | From domain | To domain | Method |
| --- | --- | --- | --- |
| data | CORE_CLK | IO_CLK | async fifo |
| data | core_clk | aux_clk | async fifo |

| Event | Tick | Signal | Register |
| --- | --- | --- | --- |
| launch | 3 | data | CTRL |
""",
    }
    result = json.loads(producer.gen_l8_timing_waveform(tmp_path, specs).path.read_text())
    crossing, other_crossing = result["clock_domain_crossings"]
    event, = result["timing_events"]
    assert crossing["source_conflict"] and "method" not in crossing
    assert {row["method"] for row in crossing["source_conflicts"]} == {"handshake", "async fifo"}
    assert other_crossing["to_domain"] == "aux_clk" and other_crossing["method"] == "async fifo"
    assert event["source_conflict"] and "tick" not in event
    assert {row["tick"] for row in event["source_conflicts"]} == {2, 3}
    for record in (crossing, event):
        assert {row["evidence"]["file"] for row in record["source_conflicts"]} == {
            "input/docs/a.md", "input/docs/b.md"}



@pytest.mark.parametrize("heading", [
    "## Historical design example",
    "Historical design example\n-------------------------",
    "Historical design examples for the\nprevious layout\n-----------------------------------",
    "Historical interface | archived\n-------------------------------",
])
def test_named_timing_rows_exclude_nested_historical_sections(tmp_path, heading):
    l8 = _timing(tmp_path, f"""{heading}
### Parts

| Domain | Frequency |
| --- | --- |
| past_clk | 25 MHz |

## Current design

| Domain | Frequency |
| --- | --- |
| live_clk | 20 MHz |
""")
    assert [domain["name"] for domain in l8["declared_clock_domains"]] == ["live_clk"]



def test_fenced_heading_cannot_hide_current_named_clock(tmp_path):
    text = """~~~md
## Historical design example
~~~

| Domain | Frequency |
| --- | --- |
| live_clk | 20 MHz |
"""
    l8 = _timing(tmp_path, text)
    assert [clock["name"] for clock in l8["declared_clock_domains"]] == ["live_clk"]


@pytest.mark.parametrize("indent", ["", "  "])
def test_named_clock_table_after_list_blank_respects_indentation(tmp_path, indent):
    rows = [
        "| Domain | Frequency |",
        "| --- | --- |",
        "| core_clk | 20 MHz |",
    ]
    table = "\n".join(indent + row for row in rows)
    l8 = _timing(tmp_path, f"- Historical example:\n\n{table}\n")
    expected = [] if indent else ["core_clk"]
    assert [clock["name"] for clock in l8.get("declared_clock_domains", [])] == expected


@pytest.mark.parametrize("separator", ["", "\n"])
def test_named_clock_table_requires_boundary_after_another_table(tmp_path, separator):
    text = """| Signal | Direction | Description |
| --- | --- | --- |
| SAMPLE | input | strobe |
""" + separator + """| Domain | Frequency |
| --- | --- |
| live_clk | 20 MHz |
"""
    l8 = _timing(tmp_path, text)
    expected = ["live_clk"] if separator else []
    assert [row["name"] for row in l8.get("declared_clock_domains", [])] == expected


@pytest.mark.parametrize("continuation", [
    "Paragraph begins here.\n    # Current timing",
    "Current timing\n    ====",
])
def test_indented_paragraph_continuation_keeps_historical_clock_scope(tmp_path, continuation):
    l8 = _timing(tmp_path, f"""## Historical example

{continuation}

| Domain | Frequency |
| --- | --- |
| old_clk | 20 MHz |
""")
    assert not l8.get("declared_clock_domains")


@pytest.mark.parametrize("table_gap", ["\n", "\n\n"])
def test_named_clock_table_respects_example_leadin(tmp_path, table_gap):
    l8 = _timing(tmp_path, f"""## Timing

For example, an earlier design used the following clocks.{table_gap}| Domain | Frequency |
| --- | --- |
| old_clk | 20 MHz |
| sample_clk | 30 MHz |

| Domain | Frequency |
| --- | --- |
| live_clk | 25 MHz |
""")
    assert [row["name"] for row in l8["declared_clock_domains"]] == ["live_clk"]


def test_preceding_table_header_is_not_an_example_leadin(tmp_path):
    l8 = _timing(tmp_path, """## Timing

Example | Value
--- | ---
old | placeholder

| Domain | Frequency |
| --- | --- |
| live_clk | 25 MHz |
""")
    assert [row["name"] for row in l8["declared_clock_domains"]] == ["live_clk"]


@pytest.mark.parametrize("sdc, expected_line, expected_period", [
    ("create_clock -period 30 [get_ports other_clk]; # -name sys_clk\n", None, None),
    ("create_clock -period 50 [get_ports other_clk]; "
     "create_clock -name sys_clk -period 40 [get_ports sys_clk]\n", None, None),
    ("create_clock -period 50 [get_ports other_clk]; "
     "create_clock -name sys_clk -period 41 [get_ports sys_clk]\n", 1, "41"),
    ("set p 40\ncreate_clock -name sys_clk -period $p [get_ports sys_clk]\nset p 50\n",
     None, None),
    ("set p 50; set copy $p; set p 40\n"
     "create_clock -name sys_clk -period $copy [get_ports sys_clk]\n", 2, "50"),
    ("set p 50; set variable p; set $variable 40\n"
     "create_clock -name sys_clk -period $p [get_ports sys_clk]\n", None, None),
    ("set p 40; set variable p; set \"$variable\" 50\n"
     "create_clock -name sys_clk -period $p [get_ports sys_clk]\n", 2, "50"),
    ("set p 50; set ignored [incr p -10]\n"
     "create_clock -name sys_clk -period $p [get_ports sys_clk]\n", None, None),
    ("set p 50; create_clock -name other_clk -period 50 "
     "[get_ports [format other_%d [incr p -10]]]\n"
     "create_clock -name sys_clk -period $p [get_ports sys_clk]\n", None, None),
    ('create_clock -name other_clk -period 30 [get_ports {sys_clk; -name sys_clk}]\n',
     None, None),
    ('create_clock -period 30 -name {other; -name sys_clk} [get_ports sys_clk]\n',
     None, None),
    ('create_clock -name sys_clk -period 5e1 [get_ports sys_clk]\n', 1, "5e1"),
])
def test_named_clock_sdc_respects_tcl_command_and_assignment_order(
    tmp_path, sdc, expected_line, expected_period,
):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "timing.sdc").write_text(sdc)
    doc = "| Domain | Frequency |\n|---|---|\n| sys_clk | 25 MHz |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    if expected_line is None:
        assert clock["freq_mhz"] == 25
        assert not clock.get("source_conflict")
    else:
        assert clock["freq_mhz"] is None
        table, sdc = clock["source_conflicts"]
        assert sdc["period_text"] == expected_period
        assert sdc["evidence"]["line"] == expected_line


def test_named_clock_conflict_retains_equal_sdc_claim(tmp_path):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "timing.sdc").write_text(
        "create_clock -name sys_clk -period 40.0 [get_ports sys_clk]\n")
    doc = "| Domain | Frequency | Freq |\n|---|---|---|\n| sys_clk | 25 MHz | 25000 kHz |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert clock["source_conflict"]
    assert len(clock["source_conflicts"]) == 3
    assert clock["source_conflicts"][-1]["period_text"] == "40.0"


@pytest.mark.parametrize("rows, nominal", [
    (["20 MHz", "at most 25 MHz", "at most 30 MHz"], 20),
    (["at most 30 MHz", "at most 25 MHz"], None),
])
def test_named_clock_combines_compatible_upper_bounds(tmp_path, rows, nominal):
    doc = "| Domain | Frequency |\n|---|---|\n" + "".join(
        f"| sys_clk | {value} |\n" for value in rows)
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert not clock.get("source_conflict")
    assert clock["freq_mhz"] == nominal
    assert clock["freq_high_mhz"] == 25
    if nominal is None:
        assert clock["frequency_text"] == "at most 25 MHz"
        assert "at most 25 MHz" in clock["evidence"]["matched_substring"]
    assert [bound["frequency_text"] for bound in clock["frequency_limits"]] == [
        value for value in rows if value.startswith("at most")]


def test_named_clock_source_column_conflict_keeps_independent_rate(tmp_path):
    doc = "| Domain | Frequency | Source | Clock source |\n|---|---|---|---|\n"
    doc += "| aux_clk | 12 MHz | pll | pll |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert clock["source_conflict"]
    assert clock["freq_mhz"] == 12
    assert clock["source_conflicts"][0]["competing_cells"]["source"] == [
        ["source", "pll"], ["clock source", "pll"]]


@pytest.mark.parametrize("other_source", ["", "**PLL_B**"])
@pytest.mark.parametrize("valid_first", [False, True])
def test_named_clock_only_valid_source_columns_compete(tmp_path, other_source, valid_first):
    sources = ("PLL_A", other_source) if valid_first else (other_source, "PLL_A")
    doc = "| Domain | Frequency | Source | Clock source |\n|---|---|---|---|\n"
    doc += f"| aux_clk | 12 MHz | {sources[0]} | {sources[1]} |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert not clock.get("source_conflict")
    assert clock["freq_mhz"] == 12
    assert clock["source_text"] == "PLL_A"
    assert doc.splitlines()[-1] == clock["evidence"]["matched_substring"]


@pytest.mark.parametrize("separate_files", [False, True])
@pytest.mark.parametrize(("second_source", "conflict"), [("PLL_B", True), ("`PLL_A`", False)])
def test_named_clock_reconciles_source_claims(tmp_path, separate_files, second_source, conflict):
    header = "| Domain | Frequency | Source |\n| --- | --- | --- |\n"
    first = "| core_clk | 25 MHz | PLL_A |\n"
    second = f"| core_clk | 25000 kHz | {second_source} |\n"
    docs = {"board.md": header + first}
    if separate_files:
        docs["timing.md"] = header + second
    else:
        docs["board.md"] += second
    result = json.loads(producer.gen_l8_timing_waveform(tmp_path, docs).path.read_text())
    clock, = result["declared_clock_domains"]
    assert clock["freq_mhz"] == 25
    assert clock.get("source_conflict", False) is conflict
    if conflict:
        assert "source_text" not in clock
        first_claim, second_claim = clock["source_conflicts"]
        assert [first_claim["source_text"], second_claim["source_text"]] == ["PLL_A", "PLL_B"]
        assert first_claim["evidence"]["file"] == "input/docs/board.md"
        assert second_claim["evidence"]["file"] == (
            "input/docs/timing.md" if separate_files else "input/docs/board.md")
        assert second_claim["evidence"]["line"] == (3 if separate_files else 4)
    else:
        assert clock["source_text"] == "PLL_A"


@pytest.mark.parametrize("second_rate", ["at most 30 MHz", "40 MHz"])
def test_named_clock_keeps_source_from_a_separate_rate_row(tmp_path, second_rate):
    result = _timing(tmp_path, f"""| Domain | Frequency | Source |
| --- | --- | --- |
| core_clk | 25 MHz | |
| core_clk | {second_rate} | PLL_A |
""")
    clock, = result["declared_clock_domains"]
    assert clock["source_text"] == "PLL_A"
    assert clock["source_evidence"]["line"] == 4
    assert clock["freq_mhz"] == (25 if second_rate.startswith("at most") else None)


@pytest.mark.parametrize("raw_first", [False, True])
def test_named_clock_source_markup_does_not_create_a_conflict(tmp_path, raw_first):
    rows = ["| core_clk | 25 MHz | PLL_A |", "| core_clk | 25 MHz | **PLL_A** |"]
    if raw_first:
        rows.reverse()
    doc = "| Domain | Frequency | Source |\n| --- | --- | --- |\n"
    clock, = _timing(tmp_path, doc + "\n".join(rows))["declared_clock_domains"]
    assert not clock.get("source_conflict")
    assert clock["source_text"] == "PLL_A"
    assert clock["freq_mhz"] == 25
    evidence = clock.get("source_evidence", clock["evidence"])
    assert evidence["line"] == (4 if raw_first else 3)


@pytest.mark.parametrize("prefix", [
    "## History",
    "## Reserved for future use",
    "Do not use the following clocks:",
    "An illustrative example follows:",
])
def test_named_clock_excludes_noncurrent_headings_and_leadins(tmp_path, prefix):
    doc = f"""{prefix}

| Domain | Frequency |
| --- | --- |
| past_clk | 25 MHz |

## Current clocks

| Domain | Frequency |
| --- | --- |
| live_clk | 20 MHz |
"""
    assert [row["name"] for row in _timing(tmp_path, doc)["declared_clock_domains"]] == ["live_clk"]


@pytest.mark.parametrize("history", ["History", "Historical timing"])
def test_empty_atx_heading_ends_history_clock_scope(tmp_path, history):
    doc = f"""## {history}

| Domain | Frequency |
| --- | --- |
| past_clk | 25 MHz |

##

| Domain | Frequency |
| --- | --- |
| live_clk | 20 MHz |
"""
    assert [row["name"] for row in _timing(tmp_path, doc)["declared_clock_domains"]] == ["live_clk"]


@pytest.mark.parametrize("prefix", [
    "The following clocks must not be used:",
    "The following clock domains must not be used:",
    "These clock domains shall not be enabled:",
    "Do not enable these clocks:",
    "## Disabled clock domains",
])
def test_disabled_clock_tables_have_no_named_claim(tmp_path, prefix):
    table = "| Domain | Frequency |\n|---|---|\n| retired_clk | 21 MHz |\n"
    assert not _timing(tmp_path, f"{prefix}\n\n{table}").get("declared_clock_domains")


@pytest.mark.parametrize("sdc, expected_mhz", [
    ("set_cmd_units -time ps\ncreate_clock -name sys_clk -period 40000 [get_ports sys_clk]\n", None),
    ("set_cmd_units -time ps\ncreate_clock -name sys_clk -period 40 [get_ports sys_clk]\n", 25000),
    ("create_clock -name sys_clk -period 80 [get_ports sys_clk]\n"
     "create_clock -name sys_clk -period 40 [get_ports sys_clk]\n", None),
    ("create_clock -name sys_clk -period 80 [get_ports sys_clk]\n"
     "delete_clock [get_clocks sys_clk]\n", None),
    ("create_clock -period 80 sys_clk\n", 12.5),
])
def test_named_clock_compares_effective_sdc(tmp_path, sdc, expected_mhz):
    constraints = tmp_path / "input" / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "timing.sdc").write_text(sdc)
    doc = "| Domain | Frequency |\n|---|---|\n| sys_clk | 25 MHz |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    if expected_mhz is None:
        assert clock["freq_mhz"] == 25
        assert not clock.get("source_conflict")
    else:
        assert clock["freq_mhz"] is None
        assert clock["source_conflicts"][-1]["freq_mhz"] == expected_mhz


def test_clock_source_accepts_complete_multi_backtick_span(tmp_path):
    doc = "| Domain | Frequency | Source | Clock source |\n|---|---|---|---|\n"
    doc += "| aux_clk | 23 MHz | ``PLL`` | PLL |\n"
    clock, = _timing(tmp_path, doc)["declared_clock_domains"]
    assert clock["freq_mhz"] == 23
    assert clock["source_conflict"]
    assert clock["source_conflicts"][0]["competing_cells"]["source"] == [
        ["source", "``PLL``"], ["clock source", "PLL"]]


def test_clock_with_competing_identity_does_not_conflict_with_named_row(tmp_path):
    doc = """| Domain | Clock name | Frequency |
|---|---|---|
| aux_clk | ref_clk | 12 MHz |

| Domain | Frequency |
|---|---|
| aux_clk | 13 MHz |
"""
    rows = _timing(tmp_path, doc)["declared_clock_domains"]
    named, = [row for row in rows if row.get("name")]
    unresolved, = [row for row in rows if not row.get("name")]
    assert named["name"] == "aux_clk" and named["freq_mhz"] == 13
    assert not named.get("source_conflict")
    assert unresolved["source_conflict"]
    assert unresolved["competing_cells"]["domain"] == [["domain", "aux_clk"], ["clock name", "ref_clk"]]


def test_event_register_conflict_preserves_tick_and_signal(tmp_path):
    doc = """| Event | Tick | Signal | Register | Set by |
|---|---|---|---|---|
| send | 12 | status | CTRL | CONF |
"""
    event, = _timing(tmp_path, doc)["timing_events"]
    assert event["source_conflict"] and "register" not in event
    assert (event["tick"], event["signal"]) == (12, "status")


def test_equal_clock_upper_bounds_keep_both_sources(tmp_path):
    header = "| Domain | Frequency |\n|---|---|\n"
    docs = {
        "a.md": header + "| sys_clk | at most 25 MHz |\n\n" + header + "| sys_clk | 25 MHz |\n",
        "b.md": header + "| SYS_CLK | at most 25000 kHz |\n",
    }
    result = json.loads(producer.gen_l8_timing_waveform(tmp_path, docs).path.read_text())
    clock, = result["declared_clock_domains"]
    assert clock["freq_mhz"] == clock["freq_high_mhz"] == 25
    assert [claim["evidence"]["file"] for claim in clock["frequency_limits"]] == [
        "input/docs/a.md", "input/docs/b.md"]
