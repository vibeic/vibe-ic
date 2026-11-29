"""A well-formed digital spec written as tables reaches the L documents.

The fixture is a made-up peripheral. Each test names the table shape whose
content the Phase 1 producers must carry into a typed field.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phase1_doc_one_shot_runner as D  # noqa: E402

SPEC = (Path(__file__).parent / "fixtures/phase1_spec_tables/peripheral_spec.md").read_text()


def _project(tmp_path, text=SPEC):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(text)
    return tmp_path, {"spec.md": text}


def _registers(tmp_path, text=SPEC):
    doc = json.loads(D.gen_l4_regmap(*_project(tmp_path, text)).path.read_text())
    return {r["name"]: r for r in doc["registers"]}


def test_fields_in_a_register_table_cell_are_structured(tmp_path):
    regs = _registers(tmp_path)
    assert [(f["field_name"], f["bits"]) for f in regs["HEAT_CTRL"]["fields"]] == [
        ("duty", "5:0"), ("strobe_bank", "9:6"), ("preheat_en", "10")]
    assert all(f["access"] == "RW" for f in regs["HEAT_CTRL"]["fields"])
    assert [(f["field_name"], f["bits"]) for f in regs["LINE_LEN"]["fields"]] == [("dots", "9:0")]


def test_a_cell_without_bit_ranges_stays_a_whole_register(tmp_path):
    fields = _registers(tmp_path)["SCRATCH"]["fields"]
    assert [f["bits"] for f in fields] == ["WHOLE_REG"]


def test_enumerated_values_in_a_cell_are_typed(tmp_path):
    regs = _registers(tmp_path)
    cmd, = regs["MOTOR_CMD"]["fields"]
    assert cmd["enumerated_values"] == [
        {"code": "1", "meaning": "FEED"}, {"code": "2", "meaning": "REVERSE"},
        {"code": "3", "meaning": "HOLD"}]
    state, = regs["HEAD_STATE"]["fields"]
    assert [v["meaning"] for v in state["enumerated_values"]] == [
        "COLD", "WARMUP", "READY", "PRINT", "FAULT"]


@pytest.mark.parametrize("cell", [
    "scratch word",                     # no range
    "Sets bit 3 when the line is done",  # a range inside prose
    "[3:0] a, [2:1] b",                 # overlapping ranges
    "[3:0] a, [7:4] a",                 # repeated name
    "[3:0]",                            # range without a name
])
def test_cell_that_is_not_a_field_list_is_refused(cell):
    from _named_register_fields import cell_fields

    assert cell_fields(cell) is None


def test_range_inside_a_field_description_is_not_a_field():
    from _named_register_fields import cell_fields

    fields = cell_fields("[7:0] gain (bit 7 is the sign), bit8 enable")
    assert [(f["field_name"], f["bits"]) for f in fields] == [("gain", "7:0"), ("enable", "8")]


def test_enumeration_that_does_not_fit_the_field_is_not_typed():
    from _named_register_fields import cell_fields

    field, = cell_fields("[1:0] mode: 1 SLOW, 2 FAST, 9 TURBO")
    assert "enumerated_values" not in field


def test_pad_table_rows_are_the_pin_table(tmp_path):
    doc = json.loads(D.gen_l1_datasheet(*_project(tmp_path)).path.read_text())
    pins = {p["name"]: p for p in doc["pin_table"]}
    assert list(pins) == [
        "SCLK", "CS_N", "MOSI", "MISO", "RST_N", "XTAL_IN", "STROBE_N", "LATCH_N",
        "DOT_CLK", "DOT_DATA", "MOT_STEP", "MOT_DIR", "TEMP_ALERT", "IRQ_N"]
    assert pins["MISO"]["mode"] == "output" and pins["SCLK"]["mode"] == "input"
    assert pins["STROBE_N"]["voltage_class"] == "3.3 V"
    assert pins["STROBE_N"]["reset_state"] == "high"
    assert pins["DOT_CLK"]["reset_state"] == "low"


def _opcodes(tmp_path, text=SPEC):
    return json.loads(D.gen_l3_cmd_protocol(*_project(tmp_path, text), {}).path.read_text())


def test_hex_value_in_a_register_table_is_not_an_opcode(tmp_path):
    doc = _opcodes(tmp_path)
    assert not {"0x30", "0x31"} & {o["hex"] for o in doc["opcodes"]}
    assert {(r["hex"], r["reason"]) for r in doc["non_command_row_refusals"]} == {
        ("0x30", "register_table_row"), ("0x31", "register_table_row")}


def test_no_response_opcode_is_written_when_the_document_states_none(tmp_path):
    by_name = {o["name"]: o for o in _opcodes(tmp_path)["opcodes"]}
    assert by_name["WRITE_REG"]["hex"] == "0x01"
    assert by_name["READ_REG"]["response_opcode_hex"] is None
    assert by_name["PRINT_LINE"]["response_opcode_hex"] is None


def _timing(tmp_path, text=SPEC):
    return json.loads(D.gen_l8_timing_waveform(*_project(tmp_path, text)).path.read_text())


def test_clock_crossings_and_events_retain_their_subjects(tmp_path):
    timing = _timing(tmp_path, SPEC + '''
## Timing validity rules

- LINE_LEN: must be nonzero before latching.
''')
    assert [(row["signal"], row["from_domain"], row["to_domain"], row["method"])
            for row in timing["clock_domain_crossings"]] == [
        ("cmd_valid", "clk_spi", "clk_sys", "two-flop synchroniser"),
        ("line_wr_ptr", "clk_spi", "clk_sys", "gray counter"),
        ("status_snapshot", "clk_sys", "clk_spi", "handshake"),
        ("heat_duty", "clk_sys", "clk_strobe", "quasi-static"),
    ]
    assert [(row["name"], row["tick"], row["signal"], row["register"])
            for row in timing["timing_events"]] == [
        ("latch_pulse", 4, "LATCH_N", "LINE_LEN"),
        ("strobe_on", 16, "STROBE_N", "HEAT_CTRL"),
        ("strobe_off", 144, "STROBE_N", "HEAT_CTRL"),
        ("motor_step", 160, "MOT_STEP", "MOTOR_CMD"),
    ]
    assert [(row["register"], row["condition"]) for row in timing["timing_validity_rules"]] == [
        ("LINE_LEN", "must be nonzero before latching."),
    ]


def test_unrelated_and_incomplete_rows_do_not_create_timing_events_or_crossings(tmp_path):
    timing = _timing(tmp_path, '''
| Event | Tick | Notes |
|---|---|---|
| start | 5 | log message |

| Signal | Source file | Destination file |
|---|---|---|
| summary | run.json | archive.json |

| Event | Tick | Signal | Register |
|---|---|---|---|
| incomplete | 7 | latch_o | |
''')
    assert not timing.get("clock_domain_crossings")
    assert not timing.get("timing_events")
    assert not timing.get("timing_validity_rules")


def test_named_clock_domains_keep_their_own_frequencies_and_source(tmp_path):
    timing = _timing(tmp_path, SPEC.replace("up to 8 MHz", "500 kHz to 8 MHz"))
    domains = {row["name"]: row for row in timing["clock_domains"]}
    assert domains["clk_sys"]["freq_mhz"] == 12
    assert domains["clk_strobe"]["freq_mhz"] == .75
    assert domains["clk_spi"]["freq_low_mhz"] == .5
    assert domains["clk_spi"]["freq_high_mhz"] == 8
    assert domains["clk_spi"]["source"] == "host SCLK pad"
    assert all(domains[name]["role"] != "synthesis_fmax" for name in
               ("clk_sys", "clk_spi", "clk_strobe"))


def test_block_format_is_bound_to_command(tmp_path):
    doc = _opcodes(tmp_path)
    packet, = doc["packet_formats"]
    assert packet["command"] == "READ_LINE"
    assert [(row["name"], row["bytes"]) for row in packet["fields"]] == [
        ("header", 3), ("payload", 768), ("crc16", 2),
    ]
    assert packet["total_bytes"] == 773
    assert packet["word_byte_order"] == "little_endian"


def test_size_table_without_command_owner_is_not_a_block_format(tmp_path):
    doc = _opcodes(tmp_path, SPEC.replace(
        "READ_LINE (opcode 0x0C) returns the latched dot line as one block.",
        "A memory budget for a stored debug file."))
    assert not doc.get("packet_formats")


def test_explicit_prose_opcodes_and_responses(tmp_path):
    doc = _opcodes(tmp_path, SPEC + '''
| Command | Description |
|---|---|
| READ_TEMP | opcode 0x6A, response opcode 0x91 |
''')
    by_name = {row["name"]: row for row in doc["opcodes"]}
    assert by_name["LOAD_LINE"]["hex"] == "0x0B"
    assert by_name["READ_TEMP"]["hex"] == "0x6A"
    assert by_name["READ_TEMP"]["response_opcode_hex"] == "0x91"
    assert "0x91" not in {row["hex"] for row in doc["opcodes"]}
    assert by_name["READ_REG"]["response_payload_template"] == []


def test_two_different_register_rows_record_conflict(tmp_path):
    project, docs = _project(tmp_path)
    docs["second.md"] = """
| Address | Name | Access | Fields |
|---|---|---|---|
| 0x0020 | HEAT_CTRL | RW | [6:0] duty, bit12 hold |
"""
    doc = json.loads(D.gen_l4_regmap(project, docs).path.read_text())
    row = next(reg for reg in doc["registers"] if reg["name"] == "HEAT_CTRL")
    conflict, = row["source_conflicts"]
    assert conflict["description"] == "[6:0] duty, bit12 hold"
    assert conflict["evidence"] == "input/docs/second.md"
    assert "input/docs/second.md" not in row.get("corroborating_evidence", [])


def test_same_register_row_in_second_source_is_not_a_conflict(tmp_path):
    project, docs = _project(tmp_path)
    docs["second.md"] = SPEC
    doc = json.loads(D.gen_l4_regmap(project, docs).path.read_text())
    assert not any(row.get("source_conflicts") for row in doc["registers"])


def test_blanket_reset_applies_to_the_declared_access_class(tmp_path):
    regs = _registers(tmp_path)
    assert regs["HEAT_CTRL"]["reset_value"] == "0"
    assert regs["MOTOR_CMD"]["default"] == "0"
    assert regs["HEAD_STATE"].get("default") in ("", None)


def test_state_register_enumeration_reaches_fsm_but_command_does_not(tmp_path):
    project, docs = _project(tmp_path)
    D.gen_l4_regmap(project, docs)
    doc = json.loads(D.gen_l6_control_logic(project, docs).path.read_text())
    assert [(row["name"], row["encoding"]) for row in doc["fsm_states"]] == [
        ("COLD", "0"), ("WARMUP", "1"), ("READY", "2"), ("PRINT", "3"), ("FAULT", "4"),
    ]


def test_memory_geometry_comes_from_named_buffer_not_unowned_dimensions():
    doc = {}
    D._v1_6_426_emit_memories(doc, {"print.md": """
The line buffer LINE_BUF is 512 x 12 bit.
An example display has a 320 x 240 pixel grid.
"""})
    memory, = doc["memories"]
    assert (memory["name"], memory["depth"], memory["width"]) == ("LINE_BUF", 512, 12)
    assert memory["geometry_status"] == "RESOLVED"


def test_two_sizes_for_the_same_named_memory_remain_a_conflict():
    doc = {}
    D._v1_6_426_emit_memories(doc, {
        "print.md": "The line buffer LINE_BUF is 512 x 12 bit.",
        "implemented.md": "LINE_BUF is a RAM.\nlogic [15:0] LINE_BUF [0:511];",
    })
    memory, = doc["memories"]
    assert memory["geometry_status"] == "SOURCE_CONFLICT"
    assert memory["width"] is None and memory["depth"] is None


def test_analog_block_declaration_does_not_require_duplicate_answer(tmp_path):
    project, docs = _project(tmp_path, """
# Heater screen

```json
{"analog_blocks": [
  {"name": "level_shift", "type": "level_shifter", "count": 1,
   "instances": [{"name": "shift_head"}], "spec": {"delay_ns": 14}},
  {"name": "bad_count", "type": "level_shifter", "count": 3,
   "instances": [{"name": "shift_aux"}], "spec": {"delay_ns": 22}}
]}
```
""")
    doc = json.loads(D.gen_l5_adi_spec(project, docs).path.read_text())
    rows = {row["name"]: row for row in doc["analog_blocks"]}
    assert rows["level_shift"]["count"] == 1
    assert rows["level_shift"]["instances"] == ["shift_head"]
    assert rows["level_shift"]["spec"] == {"delay_ns": 14}
    assert "bad_count" not in rows
    assert doc["declared_analog_block_refusals"][0]["name"] == "bad_count"


def test_register_control_prevents_pure_analog_classification(tmp_path):
    from ic_class_profile import infer_ic_class_uncached

    project, _ = _project(tmp_path)
    generated = project / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L1_DATASHEET.json").write_text('{"ic_name": "TPH8"}')
    (generated / "L5_ADI_SPEC.json").write_text('{"analog_blocks": [{"name": "level_shift"}]}')
    (generated / "L4_REGMAP.json").write_text('{"registers": []}')
    assert infer_ic_class_uncached(project)["is_pure_analog"]
    (generated / "L4_REGMAP.json").write_text(
        '{"registers": [{"name": "DRIVE", "address_int": 24, "access": "RW"}]}')
    profile = infer_ic_class_uncached(project)
    assert not profile["is_pure_analog"]
    assert profile["is_mixed_signal"]


def test_rail_expression_is_retained_instead_of_using_its_constant(tmp_path):
    from l21_doc_supply_rail_synth import derive

    project, _ = _project(tmp_path, """
## Power supplies

| Rail | Nominal | Return | Use |
|---|---|---|---|
| VCORE | 1.8 V | VSS_CORE | core |
| VDRV | VCORE + 2 V | VSS_HEAD | driver |
| Unknown | TBD | | qualifier tolerated up to 1 V |
""")
    rails = {row["rail"]: row for row in derive(project)["rails"]}
    assert set(rails) == {"VCORE", "VDRV"}
    assert rails["VDRV"]["voltage_v"] is None
    assert rails["VDRV"]["voltage_expression"] == "VCORE + 2 V"
    assert rails["VDRV"]["ground_net"] == "VSS_HEAD"


def test_vendor_library_does_not_declare_design_rails(tmp_path):
    import l21_macro_supply_rail_synth as macro_rails

    supplier = tmp_path / "input/pdk"
    supplier.mkdir(parents=True)
    (supplier / "unused.lef").write_text("""
MACRO unused
  CLASS BLOCK ;
  PIN LIB_POWER
    USE POWER ;
  END LIB_POWER
  PIN LIB_RETURN
    USE GROUND ;
  END LIB_RETURN
END unused
""")
    l21 = tmp_path / "phase1/generated_docs/L21_POWER_INTENT.json"
    l21.parent.mkdir(parents=True)
    l21.write_text('{"fields": {"power_domains": []}}')
    assert macro_rails.main([str(tmp_path), "--apply"]) == 0
    assert json.loads(l21.read_text())["fields"]["power_domains"] == []


def test_pad_list_owns_top_interface_over_inner_hdl_example(tmp_path):
    project, docs = _project(tmp_path, SPEC + """

Package: QFN

See examples/LEGACY for the older interface.
""")
    docs["prototype.md"] = """
## Block illustration

```verilog
module head_demo(input legacy_i, output legacy_o);
endmodule
```
"""
    l1 = json.loads(D.gen_l1_datasheet(project, docs).path.read_text())
    assert len(l1["pin_table"]) == l1["package_info"]["pin_count"] == 14
    assert not any("legacy" in p["name"].lower() for p in l1["pin_table"])
    l9 = json.loads(D.gen_l9_integration_spec(project, docs, {}).path.read_text())
    assert len(l9["top_ports"]) == 14
    port = next(p for p in l9["top_ports"] if p["name"] == "strobe_n")
    assert port["voltage_class"] == "3.3 V"
    assert port["reset_state"] == "high"


def test_documented_hdl_ports_still_work_without_pad_table(tmp_path):
    project, docs = _project(tmp_path, """
```verilog
module head_demo(input legacy_i, output legacy_o);
endmodule
```
""")
    l1 = json.loads(D.gen_l1_datasheet(project, docs).path.read_text())
    assert {p["name"] for p in l1["pin_table"]} == {"legacy_i", "legacy_o"}
    assert l1["package_info"] is None


def test_supply_pads_count_as_physical_pins(tmp_path):
    project, docs = _project(tmp_path, SPEC.replace(
        "| IRQ_N | output | 3.3 V | high | Interrupt to host, open drain |",
        "| IRQ_N | output | 3.3 V | high | Interrupt to host, open drain |\n"
        "| VDD | power | 3.3 V | — | core rail |\n"
        "| VSS | ground | 0 V | — | return |") + "\n\nPackage: QFN\n")
    l1 = json.loads(D.gen_l1_datasheet(project, docs).path.read_text())
    pins = {p["name"]: p for p in l1["pin_table"]}
    assert [pins[name]["mode"] for name in ("VDD", "VSS")] == ["power", "ground"]
    assert l1["package_info"]["pin_count"] == 16
    l9 = json.loads(D.gen_l9_integration_spec(project, docs, {}).path.read_text())
    assert "vdd" not in {row["name"] for row in l9["top_ports"]}
    assert "vss" not in {row["name"] for row in l9["top_ports"]}


def test_opcode_inside_command_name_cell(tmp_path):
    doc = _opcodes(tmp_path, """
## 2. Commands

| Command | Description |
|---|---|
| LOAD_PATTERN (opcode 0xB7) | queues the pattern |
""")
    op, = doc["opcodes"]
    assert (op["name"], op["hex"], op["response_opcode_hex"]) == ("LOAD_PATTERN", "0xB7", None)


def test_whole_register_enumeration_keeps_numeric_codes(tmp_path):
    regs = _registers(tmp_path, SPEC.replace(
        "[2:0] cmd: 1 FEED, 2 REVERSE, 3 HOLD", "01 FEED, 2 REVERSE, 3 HOLD"))
    field, = regs["MOTOR_CMD"]["fields"]
    assert field["bits"] == "WHOLE_REG"
    assert [(item["code"], item["meaning"]) for item in field["enumerated_values"]] == [
        ("01", "FEED"), ("2", "REVERSE"), ("3", "HOLD")]
    assert "enumerated_values" not in regs["SCRATCH"]["fields"][0]


def test_malformed_codes_do_not_create_enumeration():
    from _named_register_fields import cell_fields

    for description in ("[1:0] mode: 1FAST, 2SLOW", "[1:0] mode: 2'b2 FAST, 2'b1 SLOW"):
        field, = cell_fields(description)
        assert "enumerated_values" not in field


def test_refresh_replaces_stale_pure_analog_profile_when_registers_arrive(tmp_path):
    from ic_class_profile import detect_ic_class

    project, docs = _project(tmp_path)
    generated = project / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L1_DATASHEET.json").write_text('{"ic_name": "TPH8"}')
    (generated / "L5_ADI_SPEC.json").write_text('{"analog_blocks": [{"name": "level_shift"}]}')
    assert detect_ic_class(project)["ic_class"] == "pure_analog"

    l4 = json.loads(D.gen_l4_regmap(project, docs).path.read_text())
    assert l4["registers"]
    profile = detect_ic_class(project, refresh=True)
    assert profile["has_register_map"] and profile["is_mixed_signal"]
    assert detect_ic_class(project) == profile
