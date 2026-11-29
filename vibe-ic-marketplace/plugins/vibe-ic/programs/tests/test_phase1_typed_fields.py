"""Typed producer controls for a synthetic irrigation valve controller."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phase1_doc_one_shot_runner as producer  # noqa: E402

SPEC = (Path(__file__).parent / "fixtures/phase1_typed_fields/irrigation_valve.md").read_text()


def _emit(tmp_path, generator, text, *args):
    source = tmp_path / "input/docs/spec.md"
    source.parent.mkdir(parents=True)
    source.write_text(text)
    return json.loads(generator(tmp_path, {source.name: text}, *args).path.read_text())


@pytest.mark.parametrize("declaration", [
    "CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51, and final XOR 0x6982.",
    "CRC-16 polynomial 0xA001 (reflected), init 0x3C51, XOR-out: `0x6982`.",
    "CRC-16 normal polynomial 0x8005, reflected polynomial 0xA001, "
    "init 0x3C51 and final XOR 0x6982.",
])
def test_crc_declared_polynomial_orientation_and_final_xor(tmp_path, declaration):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, declaration, {})
    crc = doc["crc_parameters"]
    assert (crc["polynomial_hex"], crc["polynomial_reflected_hex"]) == ("0x8005", "0xA001")
    assert (crc["init_hex"], crc["xorout_hex"]) == ("0x3C51", "0x6982")
    state = int(crc["init_hex"], 16)
    for byte in b"open":
        state ^= byte
        for _ in range(8):
            state = (state >> 1) ^ (int(crc["polynomial_reflected_hex"], 16) if state & 1 else 0)
    assert state ^ int(crc["xorout_hex"], 16) == 0xEAE4


def test_worked_checksum_is_not_a_parameter_declaration(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol,
                "Worked example: CRC16 = 0x795A. State after final XOR = 0x85DE.", {})
    assert doc["crc_parameters"] is None


PAD_TABLE = """
## Logical ports

| Signal | Direction | Width | Description |
| --- | --- | --- | --- |
| ZONE_EN | Output | 4 | Zone enable vector |
| SERVICE_N | Inout | 1 | Service interrupt |

## Physical pads

| Group | Pad | Count | Direction | Class | State in reset | Drive mode | Condition |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Actuator | ZONE_EN | 8 | Output | High-current | Low | Push-pull | Always |
| Service | SERVICE_N | 1 | Inout | Custom | High-Z | Open-drain | Service mode |
| Factory | TEST_SUPPLY (optional) | 1 | Power | Test supply | Off | | When enabled |
"""


def test_pad_electrical_attributes_preserve_logical_width(tmp_path):
    doc = _emit(tmp_path, producer.gen_l1_datasheet, PAD_TABLE)
    pins = {row["name"]: row for row in doc["pin_table"]}
    zone = pins["ZONE_EN"]
    assert (zone["width"], zone["pad_count"]) == (4, 8)
    assert (zone["pad_class"], zone["reset_state"], zone["drive_mode"]) == (
        "High-current", "Low", "Push-pull")
    service = pins["SERVICE_N"]
    assert (service["pad_class"], service["pad_condition"], service["drive_mode"]) == (
        "Custom", "Service mode", "Open-drain")
    assert service["io_standard"] is None
    assert pins["TEST_SUPPLY"]["optional"] is True


def test_conflicting_pad_direction_is_explicit(tmp_path):
    spec = PAD_TABLE.replace("ZONE_EN | 8 | Output", "ZONE_EN | 8 | Input")
    doc = _emit(tmp_path, producer.gen_l1_datasheet, spec)
    zone = next(row for row in doc["pin_table"] if row["name"] == "ZONE_EN")
    assert zone["direction_conflict"] == {"pad_table": "input", "logical_table": "output"}
    assert "width" not in zone


REGISTER_TABLE = """
## Register map

| Address | Name | Access | Fields | Notes |
| --- | --- | --- | --- | --- |
| 0x54 | VALVE_PHASE | RO | [3:0] | |
| 0x58 | PULSE_LIMIT | RW | [7:0] 5–90 seconds | |
| 0x5C | WINDOW_DURATION | RO | 30 seconds ([7:0]) | |
| 0x60 | ZONE_GATE | RW | bit 2, bit 3 gate flags; bit 4 valve_latch | |
| 0x64 | MISC_CONTROL | RW | Reserved word | bit 7 is mentioned |
| 0x68 | OVERLAP | RW | [3:0] start, [2:1] stop | |
"""


def test_register_cell_preserves_unnamed_ranges_and_local_meaning(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, REGISTER_TABLE)
    fields = {reg["name"]: reg["fields"] for reg in doc["registers"]}
    phase, = fields["VALVE_PHASE"]
    assert (phase["bits"], phase["field_name"]) == ("3:0", "VALVE_PHASE")
    limit, = fields["PULSE_LIMIT"]
    assert (limit["bits"], limit["description"]) == ("7:0", "5–90 seconds")
    duration, = fields["WINDOW_DURATION"]
    assert (duration["bits"], duration["description"]) == ("7:0", "30 seconds")
    assert [(f["bits"], f["description"]) for f in fields["ZONE_GATE"]] == [
        ("3:2", "gate flags"), ("4", "")]


def test_register_notes_and_overlaps_do_not_declare_fields(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, REGISTER_TABLE)
    fields = {reg["name"]: reg["fields"] for reg in doc["registers"]}
    assert [field["bits"] for field in fields["MISC_CONTROL"]] == ["WHOLE_REG"]
    assert [field["bits"] for field in fields["OVERLAP"]] == ["WHOLE_REG"]


ENCODING_TABLE = """
## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x54 | ELAPSED_TICKS | RO | [1:0] ticks |
| 0x58 | WATER_MODE | RW | [1:0] selector: 0 LOCAL, 1 TIMER, 2 REMOTE |

## Service report flags

- 00 = DIAGNOSTIC
- 11 = MAINTENANCE
"""


def test_encoding_declarations_are_bound_to_their_own_field(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, ENCODING_TABLE)
    assert all(len(reg["fields"]) == 1 for reg in doc["registers"])
    fields = {reg["name"]: reg["fields"][0] for reg in doc["registers"]}
    assert fields["WATER_MODE"]["enumerated_values"] == [
        {"code": "0", "meaning": "LOCAL"}, {"code": "1", "meaning": "TIMER"},
        {"code": "2", "meaning": "REMOTE"},
    ]
    assert not fields["WATER_MODE"].get("encoding")
    assert not fields["ELAPSED_TICKS"].get("encoding")
    assert not fields["ELAPSED_TICKS"].get("enumerated_values")


ORDERED_LABELS = """
## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x78 | VALVE_FAULT | RO | bits 2 through 4 follow the ordered list in "Valve fault labels" |
| 0x7C | OTHER_FAULT | RO | bits 2 through 5 follow the ordered list in "Valve fault labels" |

## Valve fault labels

1. OVERFLOW
2. SENSOR_OPEN
3. DRIVE_TIMEOUT
"""


def test_explicit_ordered_section_maps_register_bits(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, ORDERED_LABELS)
    fields = {reg["name"]: reg["fields"] for reg in doc["registers"]}
    assert [(f["bits"], f["field_name"]) for f in fields["VALVE_FAULT"]] == [
        ("2", "OVERFLOW"), ("3", "SENSOR_OPEN"), ("4", "DRIVE_TIMEOUT")]
    assert [f["bits"] for f in fields["OTHER_FAULT"]] == ["WHOLE_REG"]


def test_unordered_label_list_has_no_bit_mapping(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap,
                ORDERED_LABELS.replace("1. ", "- ").replace("2. ", "- ").replace("3. ", "- "))
    assert all([f["bits"] for f in reg["fields"]] == ["WHOLE_REG"] for reg in doc["registers"])


EVENT_TABLE = """
## Valve timing schedule

| Tick | Time | Event | Register | Clock domain |
| --- | --- | --- | --- | --- |
| 2, 5, 8 | | SAMPLE_IN rising edge if armed | SAMPLE_CTL.arm | clk_valve |
| next cycle | | VALVE_EN falling edge | ZONE_GATE.valve_latch | clk_valve |
| 9 | 25 ns | Sample if armed | SAMPLE_CTL.arm | clk_valve |
"""


def test_timing_table_binds_in_cell_signals_and_relative_ticks(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, EVENT_TABLE)
    events = {event["signal"]: event for event in doc.get("timing_events", [])}
    sample = events["SAMPLE_IN"]
    assert (sample["ticks"], sample["edge"], sample["condition"]) == (
        [2, 5, 8], "rising", "armed")
    assert (sample["clock_domain"], sample["register"]) == ("clk_valve", "SAMPLE_CTL.arm")
    assert events["VALVE_EN"]["relative_cycle"] == 1
    assert events["VALVE_EN"]["edge"] == "falling"
    assert set(events) == {"SAMPLE_IN", "VALVE_EN"}


def test_unbound_timing_event_and_frequency_benchmark_are_refused(tmp_path):
    text = EVENT_TABLE.split("| 2, 5, 8")[0] + \
        "| 9 | 25 ns | Sample if armed | SAMPLE_CTL.arm | clk_valve |\n"
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform,
                text + "\nBench measurement: 11 MHz.\n")
    assert not doc.get("timing_events")


DETAILED_REGISTER_ROWS = """
## Register map overview

| Address | Name | Access | Description |
| --- | --- | --- | --- |
| 0x90–0x98 | WATER_ACCOUNTING | RO | Accounting register group |
| 0x9C | FAULT_COUNT | RO | Fault counter |

## Register details

| Address | Name | Access | Fields | Now |
| --- | --- | --- | --- | --- |
| 0x90 | FLOW_COUNT | ro | [7:0] pulses | 0x2A |
| 0x94 | SERVICE_STATE | ro | [2:0] state | 0x02 |
| 0x9C | FAULT_COUNT | rw | [5:0] count | 0x2D |
"""


def test_detailed_register_rows_carry_fields_and_stated_value(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, DETAILED_REGISTER_ROWS)
    rows = {row["name"]: row for row in doc["registers"]}
    flow = rows["FLOW_COUNT"]
    assert flow["declared_current_value"] == "0x2A"
    assert flow.get("reset_value") in ("unspecified", None)
    assert [(f["bits"], f["field_name"], f["access"]) for f in flow["fields"]] == [
        ("7:0", "pulses", "RO")]
    assert [f["bits"] for f in rows["SERVICE_STATE"]["fields"]] == ["2:0"]


def test_detailed_register_row_does_not_override_conflicting_access(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, DETAILED_REGISTER_ROWS)
    fault = next(row for row in doc["registers"] if row["name"] == "FAULT_COUNT")
    assert fault["access"] == "RO"
    assert "declared_current_value" not in fault
    assert fault["source_conflicts"][0]["access"] == "RW"


CROSSING_TABLE = """
## Clock crossings

| Index | Signal | From → to | Method | Condition |
| --- | --- | --- | --- | --- |
| 1 | sample_ready | clk_meter → clk_valve | two-stage synchronizer | Rising edge |
| 2 | zone_status | clk_host ↔ clk_valve | handshake | While enabled |
| 3 | packet_data | clk_host → clk_valve | stable bus | After request |
| 4 | ambiguous_signal | clk_host or clk_valve | handshake | |

A timing sketch shows valve_event → immediate_update.
"""


def test_combined_clock_crossing_column_keeps_endpoints(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, CROSSING_TABLE)
    crossings = {entry["signal"]: entry for entry in doc.get("clock_domain_crossings", [])}
    assert (crossings["sample_ready"]["from_domain"],
            crossings["sample_ready"]["to_domain"]) == ("clk_meter", "clk_valve")
    assert crossings["zone_status"]["bidirectional"] is True
    assert crossings["packet_data"]["condition"] == "After request"
    assert set(crossings) == {"sample_ready", "zone_status", "packet_data"}


def test_ambiguous_or_unrelated_arrows_do_not_declare_crossings(tmp_path):
    text = "\n".join(row for row in CROSSING_TABLE.splitlines()
                     if not row.startswith(("| 1 ", "| 2 ", "| 3 ")))
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, text)
    assert not doc.get("clock_domain_crossings")


COMMAND_DETAIL_TABLE = """
## Commands

| Command | Opcode | Request | Reply | Effect |
| --- | --- | --- | --- | --- |
| BLEED_ZONE | 0x76 | 3 bytes | none | Disable valve drive |
| READ_METER | 0x77 | 1 byte | 4 bytes | Read counter |
| WRITE_ZONE | 0x78 | variable payload | unspecified | Select target |
| RESERVED | 0x79 | | | |

BLEED_ZONE is allowed only in service mode.
"""


def test_dispatch_table_types_command_lengths_and_admission(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, COMMAND_DETAIL_TABLE, {})
    ops = {op["name"]: op for op in doc["opcodes"]}
    bleed = ops["BLEED_ZONE"]
    assert (bleed["rx_len"], bleed["tx_len"], bleed["reply_policy"]) == (3, 0, "none")
    assert (bleed["effect"], bleed["admission_condition"]) == (
        "Disable valve drive", "service mode")
    assert (ops["READ_METER"]["rx_len"], ops["READ_METER"]["tx_len"]) == (1, 4)
    assert [row["hex"] for row in doc["reserved_opcodes"]] == ["0x79"]
    assert "RESERVED" not in ops


def test_unspecified_reply_is_not_replyless(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, COMMAND_DETAIL_TABLE, {})
    op = next(op for op in doc["opcodes"] if op["name"] == "WRITE_ZONE")
    assert (op["rx_len"], op["tx_len"]) == ("var", "var")
    assert "reply_policy" not in op


STATE_TABLES = """
## Meter FSM states

| State | Encoding | Behaviour |
| --- | --- | --- |
| IDLE | 0b00 | Wait for a request |
| SAMPLE | 0b01 | Capture the flow rate |
| Reserved | 0b11 | Do not enter |

## Valve FSM states

| State | Encoding | Behaviour |
| --- | --- | --- |
| IDLE | 0b10 | Keep valves closed |
| OPEN | 0b11 | Enable the selected valve |
"""


def test_state_encoding_tables_preserve_machine_scope(tmp_path):
    doc = _emit(tmp_path, producer.gen_l6_control_logic, STATE_TABLES)
    states = [state for state in doc["fsm_states"] if state["name"] == "IDLE"]
    assert {state["encoding"] for state in states} == {"0b00", "0b10"}
    assert len({state["fsm_machine"] for state in states}) == 2
    assert [row["encoding"] for row in doc["fsm_reserved_encodings"]] == ["0b11"]
    assert not any(row["name"].lower() == "reserved" for row in doc["fsm_states"])


def test_contradictory_state_codes_remain_unresolved(tmp_path):
    text = STATE_TABLES.replace("| SAMPLE |", "| IDLE | 0b10 | Contradiction |\n| SAMPLE |")
    doc = _emit(tmp_path, producer.gen_l6_control_logic, text)
    blocked = [row for row in doc["fsm_states"] if row.get("encoding_conflicts")]
    state, = blocked
    assert state["name"] == "IDLE"
    assert set(state["encoding_conflicts"]) == {"0b00", "0b10"}
    assert not state.get("encoding")


INHERITED_LAYOUT = """
## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0xA0 | VALVE_STATUS | RO | bit0 ready, bit1 jam |
| 0xA4 | VALVE_MASK | RW | same bits as VALVE_STATUS |
| 0xA8 | SECOND_MASK | WO | same bits as the previous register |
| 0xAC | OTHER_MASK | RW | same bits as UNKNOWN_STATUS |
"""


def test_explicit_register_layout_inheritance_keeps_target_access(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, INHERITED_LAYOUT)
    rows = {row["name"]: row for row in doc["registers"]}
    for name, access in (("VALVE_MASK", "RW"), ("SECOND_MASK", "WO")):
        assert [(field["bits"], field["field_name"], field["access"])
                for field in rows[name]["fields"]] == [("0", "ready", access), ("1", "jam", access)]


def test_unresolved_layout_reference_is_not_a_field_declaration(tmp_path):
    doc = _emit(tmp_path, producer.gen_l4_regmap, INHERITED_LAYOUT)
    row = next(reg for reg in doc["registers"] if reg["name"] == "OTHER_MASK")
    assert [field["bits"] for field in row["fields"]] == ["WHOLE_REG"]
    assert row["layout_reference_unresolved"] == "UNKNOWN_STATUS"


SHARED_FRAME = """
## Commands
- REPORT_FLOW (opcode 0x84)
- REPORT_PRESSURE (opcode 0x85)

## Meter report frame

Used by REPORT_FLOW and REPORT_PRESSURE.
Direction: response.
Most significant byte first.
CRC covers bytes 0–5.

### Header

| Field | Byte offset |
| --- | --- |
| status | 0 |

### Payload

| Field | Byte range | Optional |
| --- | --- | --- |
| counter | 1–4 | No |
| flags | 5 | Yes |

### Trailer

| Field | Byte range |
| --- | --- |
| crc | 6–7 |

## Worked example frame

REPORT_FLOW and REPORT_PRESSURE return sample bytes 8–9.
"""


def test_shared_frame_keeps_split_regions_and_command_bindings(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, SHARED_FRAME, {})
    packet, = doc["packet_formats"]
    assert packet["commands"] == ["REPORT_FLOW", "REPORT_PRESSURE"]
    assert packet["direction"] == "response"
    assert packet["word_byte_order"] == "big_endian"
    assert packet["crc_coverage"] == {"start_byte": 0, "end_byte": 5}
    assert [(f["name"], f["byte_offset"], f["bytes"], f["region"])
            for f in packet["fields"]] == [
        ("status", 0, 1, "Header"), ("counter", 1, 4, "Payload"),
        ("flags", 5, 1, "Payload"), ("crc", 6, 2, "Trailer")]
    assert packet["fields"][2]["optional"] is True


def test_unrelated_frame_example_does_not_declare_packet_format(tmp_path):
    text = SHARED_FRAME.split("## Meter report frame")[0] + SHARED_FRAME.split("## Worked example frame")[1]
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, text, {})
    assert not doc.get("packet_formats")


SUPPLY_TABLES = """
## Power rails

| Rail | Nominal |
| --- | --- |
| PUMP_PWR, return PUMP_RTN | 3.6 V |
| BOOST_PWR, return PUMP_PWR | PUMP_PWR + 2.4 V |
| PUMP_RTN | 0 V |

## Signal voltage classes

| Pad | Direction | Voltage |
| --- | --- | --- |
| VDD_SENSE | Input | 3.6 V |
| VALVE_EN | Output | 3.6 V |
| TEST_PWR | Power | 1.2 V |
"""


def test_supply_tables_preserve_returns_and_floating_references(tmp_path):
    from l21_doc_supply_rail_synth import derive

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "rails.md").write_text(SUPPLY_TABLES)
    rails = {rail["rail"]: rail for rail in derive(tmp_path)["rails"]}
    assert rails["PUMP_PWR"]["ground_net"] == "PUMP_RTN"
    assert rails["BOOST_PWR"]["reference_net"] == "PUMP_PWR"
    assert "ground_net" not in rails["BOOST_PWR"]
    assert rails["BOOST_PWR"]["voltage_expression"] == "PUMP_PWR + 2.4 V"


def test_voltage_class_does_not_make_a_signal_a_supply(tmp_path):
    from l21_doc_supply_rail_synth import derive

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "rails.md").write_text("".join(
        ["## Signal voltage classes", SUPPLY_TABLES.split("## Signal voltage classes")[1]]))
    assert {rail["rail"] for rail in derive(tmp_path)["rails"]} == {"TEST_PWR"}


ADMISSION_RULES = """
## Job setup

Validate configuration at START_ZONE:
- OPEN_TICK + DWELL_TICKS ≤ CYCLE_TICKS.
- 4 ticks ≤ FLUSH_TICK < PERIOD_TICKS.

## Worked example
- SAMPLE_TICK < END_TICK.
"""


def test_configuration_admission_bullets_bind_operation_and_inequality(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, ADMISSION_RULES)
    rules = doc["timing_validity_rules"]
    assert [r["operation"] for r in rules] == ["START_ZONE", "START_ZONE"]
    assert rules[0]["operands"] == ["OPEN_TICK", "DWELL_TICKS", "CYCLE_TICKS"]
    assert rules[0]["operators"] == ["<="]
    assert rules[1]["operators"] == ["<=", "<"]
    assert rules[1]["condition"] == "4 ticks ≤ FLUSH_TICK < PERIOD_TICKS."


def test_an_inequality_in_a_worked_example_does_not_declare_a_rule(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform,
                "## Worked example\n- SAMPLE_TICK < END_TICK.\n")
    assert not doc.get("timing_validity_rules")


LOGICAL_BLOCKS = """
## Digital blocks

| Block | Function | Clock domain | Source |
| --- | --- | --- | --- |
| Meter sampler | Collect the pulse count | clk_meter | Meter specification |
| Valve sequencer | Drive zone changes | clk_valve | Valve timing rules |

## Proposed alternatives

| Block | Function | Clock domain | Source |
| --- | --- | --- | --- |
| Boost sequencer | Optional future controller | clk_valve | Feasibility report |
"""


def test_logical_block_declarations_preserve_function_and_domain(tmp_path):
    doc = _emit(tmp_path, producer.gen_l9_integration_spec, LOGICAL_BLOCKS, {})
    assert [(row["name"], row["function"], row["clock_domain"])
            for row in doc["logical_blocks"]] == [
        ("Meter sampler", "Collect the pulse count", "clk_meter"),
        ("Valve sequencer", "Drive zone changes", "clk_valve")]
    assert doc["logical_blocks"][0]["source_reference"] == "Meter specification"


def test_declarative_blocks_do_not_create_hdl_instances(tmp_path):
    doc = _emit(tmp_path, producer.gen_l9_integration_spec, LOGICAL_BLOCKS, {})
    assert not doc.get("submodules")
    assert all("module" not in row for row in doc.get("logical_blocks", []))


CLOCK_AUTHORITY = """
## Rejected faster alternative

Primary clock is 48 MHz.

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_meter | 48 MHz | external pad REF_IN |

## Selected clocks

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_meter | 12 MHz | external pad REF_IN |
| clk_serial | up to 3 MHz | host SCLK pad |
| clk_valve | 250 kHz | internal oscillator |
"""


def test_clock_domains_use_declared_pad_bindings_and_active_rates(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, CLOCK_AUTHORITY)
    domains = {row["name"]: row for row in doc["clock_domains"]}
    assert (domains["clk_meter"]["freq_mhz"], domains["clk_meter"]["source_pin"]) == (12, "REF_IN")
    assert (domains["clk_serial"]["domain_kind"], domains["clk_serial"]["source_pin"]) == (
        "primary", "SCLK")
    assert domains["clk_valve"]["domain_kind"] == "secondary"
    assert domains["clk_valve"].get("source_pin") is None
    assert 48 not in {row.get("freq_mhz") for row in doc["clock_domains"]}


def test_selected_faster_clock_remains_admitted(tmp_path):
    revised = CLOCK_AUTHORITY.replace("Rejected faster alternative", "Selected faster clock").split(
        "## Selected clocks")[0]
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, revised)
    meter = next(row for row in doc["clock_domains"] if row["name"] == "clk_meter")
    assert meter["freq_mhz"] == 48


COMPOUND_CLOCKS = """
## Clock domains

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_meter | nominal 12 MHz; 10–14 MHz; duty 45–55% | external pad REF_IN |
| clk_pump | clk_meter × 4 (example 48 MHz) | PLL |
| clk_host | up to 3 MHz | external pad SCLK |
"""


def test_compound_frequency_cell_keeps_roles_and_units(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, COMPOUND_CLOCKS)
    domains = {row["name"]: row for row in doc["clock_domains"]}
    meter = domains["clk_meter"]
    assert (meter["freq_nominal_mhz"], meter["freq_low_mhz"], meter["freq_high_mhz"]) == (12, 10, 14)
    assert (meter["duty_min_percent"], meter["duty_max_percent"]) == (45, 55)
    pump = domains["clk_pump"]
    assert pump["frequency_expression"] == "clk_meter × 4"
    assert pump["freq_example_mhz"] == 48
    assert pump["freq_high_mhz"] is None


def test_upper_bound_only_clock_does_not_gain_a_lower_bound(tmp_path):
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, COMPOUND_CLOCKS)
    host = next(row for row in doc["clock_domains"] if row["name"] == "clk_host")
    assert host["freq_high_mhz"] == 3
    assert host["freq_low_mhz"] is None
    assert "freq_nominal_mhz" not in host


def test_declared_package_leads_and_die_pads_are_independent(tmp_path):
    spec = PAD_TABLE + """
## Package
Proposed package: QFN with 24 leads and a 5 × 4 mm body.
The die has 29 die pads.
"""
    doc = _emit(tmp_path, producer.gen_l1_datasheet, spec)
    package = doc["package_info"]
    assert (package["package_type"], package["pin_count"], package["die_pad_count"]) == (
        "QFN", 24, 29)
    assert package["body_dimensions_mm"] == [5, 4]
    assert package["status"] == "proposed"


def test_package_free_macro_does_not_gain_package_from_ports(tmp_path):
    doc = _emit(tmp_path, producer.gen_l1_datasheet, PAD_TABLE)
    assert doc["package_info"] is None


MEMORY_DECLARATION = """
## Memory

FIFO zone_queue: 16 × 12 bits.
The zone_queue implementation is latch-based with a registered read and a read latency of 2 cycles.

```verilog
reg [11:0] zone_queue [0:15];
```

## Future alternative
The zone_queue implementation is compiled SRAM with a read latency of 1 cycle.
"""


def test_memory_implementation_and_latency_come_from_active_declaration(tmp_path):
    doc = _emit(tmp_path, producer.gen_l9_integration_spec, MEMORY_DECLARATION, {})
    memory = next(row for row in doc["memories"] if row["name"] == "zone_queue")
    assert (memory["depth"], memory["width"]) == (16, 12)
    assert (memory["implementation"], memory["read_latency_cycles"]) == ("latch-based", 2)
    assert memory["read_timing"] == "registered"


def test_disagreeing_memory_geometry_is_still_unresolved(tmp_path):
    text = MEMORY_DECLARATION.replace("reg [11:0]", "reg [8:0]")
    doc = _emit(tmp_path, producer.gen_l9_integration_spec, text, {})
    memory = next(row for row in doc["memories"] if row["name"] == "zone_queue")
    assert memory["geometry_status"] == "SOURCE_CONFLICT"
    assert (memory["depth"], memory["width"]) == (None, None)


RESET_LIFECYCLE = """
# Greenhouse timer

**Chip name:** `GREENHOUSE_TIMER`

## Ports

| Pad | Direction | State in reset | Purpose |
| --- | --- | --- | --- |
| RESET_N | Input | Low | Reset |
| SCLK | Input | Low | Host clock |

## Reset timing

RESET_N: active-low reset, asynchronous assertion, synchronous release to clk_valve and clk_host with 2 stages.
RESET_N minimum pulse width: 14 ns.
"""


def _emit_reset(tmp_path, text):
    _emit(tmp_path, producer.gen_l1_datasheet, text)
    extracted = {"spec.md": text}
    doc = json.loads(producer.gen_l9_integration_spec(tmp_path, extracted, {}).path.read_text())
    producer._v1_6_369_emit_reset_domains(doc, extracted)
    return doc


def test_reset_lifecycle_preserves_asymmetric_domain_phases_and_pulse_width(tmp_path):
    doc = _emit_reset(tmp_path, RESET_LIFECYCLE)
    reset, = doc["reset_domains"]
    assert (reset["polarity"], reset["sync"]) == ("active_low", "asynchronous")
    assert {row["clock"] for row in reset["domain_bindings"]} == {"clk_host", "clk_valve"}
    for row in reset["domain_bindings"]:
        assert (row["assertion"], row["release"], row["release_clock"]) == (
            "asynchronous", "synchronous", row["clock"])
        assert row["minimum_pulse_width_ns"] == 14


def test_reset_contradiction_does_not_select_one_assertion_mode(tmp_path):
    text = RESET_LIFECYCLE + "\nRESET_N has synchronous assertion.\n"
    doc = _emit_reset(tmp_path, text)
    reset, = doc["reset_domains"]
    assert reset["sync"] == "unknown"
    assert all(row["assertion"] == "unknown" for row in reset["domain_bindings"])


COMPARATOR_ROWS = [
    {"name": "Comparator threshold at tank_sense", "target": 1.25, "unit": "V"},
    {"name": "Comparator threshold at pressure_sense", "target": 0.85, "unit": "V"},
    {"name": "Comparator trip time at tank_sense", "max": 12, "unit": "ns"},
    {"name": "Vout", "target": 1.80, "unit": "V"},
]


def comparator_document(rows):
    declaration = {"analog_blocks": [{
        "name": "water_monitor", "type": "comparator", "count": 1,
        "instances": [{"name": "monitor_core"}], "spec": {"specs": rows},
    }]}
    return "# Irrigation valve monitor\n\n```json\n" + json.dumps(declaration, indent=2) + "\n```\n"


def test_comparator_spec_quantities_keep_their_explicit_node_scope(tmp_path):
    from analog_real_corner_sweep import l5_block_specs

    doc = _emit(tmp_path, producer.gen_l5_adi_spec, comparator_document(COMPARATOR_ROWS))
    assert any(block["name"] == "water_monitor" for block in doc["analog_blocks"])
    bound = l5_block_specs(tmp_path, "water_monitor", "comparator")
    assert {key: row["value"] for key, row in bound.items()} == {
        "comparator_threshold__tank_sense": 1.25,
        "comparator_threshold__pressure_sense": 0.85,
        "comparator_trip_time__tank_sense": 12,
        "vout": 1.80,
    }


def test_ambiguous_comparator_limits_do_not_bind(tmp_path):
    from analog_real_corner_sweep import l5_block_specs

    spec = comparator_document([*COMPARATOR_ROWS,
        {"name": "Comparator threshold at tank_sense", "target": 0.90, "unit": "V"},
        {"name": "Comparator trip time at pressure_sense", "unit": "ns"},
    ])
    _emit(tmp_path, producer.gen_l5_adi_spec, spec)
    bound = l5_block_specs(tmp_path, "water_monitor", "comparator")
    assert "comparator_threshold__tank_sense" not in bound
    assert "comparator_trip_time__pressure_sense" not in bound
    assert bound["vout"]["value"] == 1.80


def test_bound_comparator_rows_still_need_a_native_measurement(tmp_path):
    from flow_native_analog import declared_spec_checks

    _emit(tmp_path, producer.gen_l5_adi_spec, comparator_document(COMPARATOR_ROWS))
    rows = declared_spec_checks(tmp_path)
    measured_targets = [row for row in rows if row["name"].startswith("Comparator")]
    assert len(measured_targets) == 3
    assert {row["status"] for row in measured_targets} == {"NOT_MEASURED"}


SHARED_REQUEST = """
## Commands
| Command | Opcode | Request | Reply |
| --- | --- | --- | --- |
| READ_PRESSURE | 0x83 | uses Meter request frame | 2 bytes |
| READ_LEVEL | 0x84 | uses Meter request frame | 2 bytes |
| READ_RUNTIME | 0x85 | variable payload | 4 bytes |

## Meter request frame

Used by READ_PRESSURE and READ_LEVEL.
Direction: request.
Total frame size is 3 bytes.

| Field | Byte range |
| --- | --- |
| selector | 0 |
| channel | 1–2 |
"""


def test_request_length_can_inherit_an_explicit_shared_frame(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, SHARED_REQUEST, {})
    lengths = {row["name"]: row["rx_len"] for row in doc["opcodes"]}
    assert lengths == {"READ_PRESSURE": 3, "READ_LEVEL": 3, "READ_RUNTIME": "var"}


def test_worked_example_table_does_not_extend_a_packet(tmp_path):
    text = SHARED_FRAME.replace("## Worked example frame", """### Worked example

| Field | Byte offset |
| --- | --- |
| dummy | 99 |

## Worked example frame""")
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, text, {})
    packet, = doc["packet_formats"]
    assert {row["name"] for row in packet["fields"]} == {"status", "counter", "flags", "crc"}


def test_local_reset_release_condition_stays_in_its_domain(tmp_path):
    text = RESET_LIFECYCLE.replace(
        "synchronous release to clk_valve and clk_host with 2 stages.",
        "synchronous release to clk_valve with 2 stages.\n"
        "RESET_N: active-low reset, asynchronous assertion, "
        "synchronous release to clk_host with 2 stages when host_ready.")
    doc = _emit_reset(tmp_path, text)
    reset, = doc["reset_domains"]
    rows = {row["clock"]: row for row in reset["domain_bindings"]}
    assert rows["clk_host"]["release_condition"] == "host_ready"
    assert "release_condition" not in rows["clk_valve"]
    assert rows["clk_host"]["release"] == "synchronous"


def test_supply_row_can_state_voltage_and_return_with_the_rail_name(tmp_path):
    from l21_doc_supply_rail_synth import derive

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "rails.md").write_text("""
## Actuator power supplies
| Rail | Purpose |
| --- | --- |
| CIRC_PWR (3.6 V), return CIRC_RTN | Pump driver |
| CIRC_RTN (0 V) | Pump return |
""")
    rows = {row["rail"]: row for row in derive(tmp_path)["rails"]}
    assert (rows["CIRC_PWR"]["voltage_v"], rows["CIRC_PWR"]["ground_net"]) == (3.6, "CIRC_RTN")
    assert rows["CIRC_RTN"]["use"] == "GROUND"


def test_partial_pad_list_keeps_independent_logical_ports_and_reset(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    l1 = _emit(tmp_path, producer.gen_l1_datasheet, spec)
    pins = {row["name"]: row for row in l1["pin_table"]}
    assert pins["VENT_OPEN"]["declared_pad"]
    assert pins["LAMP_DATA"]["width"] == 3
    assert not pins["LAMP_DATA"].get("declared_pad")
    assert "RESET_N" in pins
    assert {"INTERNAL_NODE", "sample_internal_i", "sample_internal_o"}.isdisjoint(pins)

    extracted = {"spec.md": spec}
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, extracted, {}).path.read_text())
    producer._v1_6_369_emit_reset_domains(l9, extracted)
    ports = {row["name"].upper() for row in l9["top_ports"]}
    assert {"VENT_OPEN", "LAMP_DATA", "RESET_N"} <= ports
    assert {"INTERNAL_NODE", "PANEL_SUPPLY"}.isdisjoint(ports)
    assert {row["name"].upper() for row in l9["reset_domains"]} == {"RESET_N"}
    assert pins["PANEL_SUPPLY"]["mode"] == "power"


def test_register_codes_bind_across_a_named_range_and_bit_slice(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l4_regmap, spec)
    fields = {reg["name"]: {field["bits"]: field for field in reg["fields"]}
              for reg in doc["registers"] if reg.get("fields")}
    for name in ("LAMP_CFG0", "LAMP_CFG1", "LAMP_CFG2"):
        profile = fields[name]["2:0"]
        assert profile["enumerated_values"] == [
            {"code": "0", "meaning": "Use the local timer"},
            {"code": "1", "meaning": "Follow the daylight sensor"},
            {"code": "4", "meaning": "Rejected"},
        ]
        assert profile["enumeration_default"] == "0"
    assert fields["VENT_STATUS"]["3:0"]["enumerated_values"] == [
        {"code": "0x0", "meaning": "Closed"},
        {"code": "0x2", "meaning": "Half open"},
    ]
    assert fields["SHADE_CFG"]["2:0"]["enumerated_values"] == [
        {"code": "0", "meaning": "Manual control"},
        {"code": "2", "meaning": "Automatic glare control"},
    ]
    for name, bits in (("LAMP_CFG0", "5:3"), ("OTHER_CFG", "2:0"), ("LAMP_CFG3", "2:0")):
        assert not fields[name][bits].get("enumerated_values")
        assert not fields[name][bits].get("encoding")


def test_qualified_grouped_pads_keep_shared_count_and_named_reset_state(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l1_datasheet, spec)
    pins = {row["name"]: row for row in doc["pin_table"]}
    for name in ("LAMP_A", "LAMP_B"):
        pad = pins[name]
        assert (pad["mode"], pad["drive_mode"], pad["reset_state"]) == (
            "output", "open-drain", "High-Z")
        assert "pad_count" not in pad
        assert pad["group_pad_count"] == 2
    assert pins["LAMP_C"]["optional"]
    assert pins["LAMP_C"]["reset_state"] == "High-Z"
    assert pins["LAMP_C"]["reset_state_reference"] == "LAMP_A"
    assert pins["LAMP_D"]["reset_state"] == "Same as UNKNOWN_PAD"
    assert "DUMMY_PIN" not in pins


def test_schedule_controller_and_validation_intro_bind_without_inventing_edges(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, spec)
    events = {event["name"]: event for event in doc.get("timing_events", [])}
    warming = events["End of warming"]
    assert (warming["controller"], warming["tick"], warming["clock_domain"]) == (
        "LAMP_CFG0", 1, "clk_panel")
    assert "signal" not in warming
    hold = events["LAMP_DATA remains high"]
    assert (hold["signal"], hold["level"], hold["ticks"]) == ("LAMP_DATA", "high", [2, 4, 8])
    assert "edge" not in hold
    assert events["VENT_OPEN rises"]["edge"] == "rising"
    assert "Unbound example" not in events
    rules = [rule for rule in doc["timing_validity_rules"]
             if rule.get("operation") == "APPLY_PROFILE"]
    assert [(rule["operands"], rule["operators"]) for rule in rules] == [
        (["LAMP_DELAY", "LAMP_PERIOD"], ["<="]),
        (["WARMUP_TICKS", "BASE_TICKS", "EXTRA_TICKS"], ["="]),
    ]


def test_named_spi_framing_binds_shared_request_and_scoped_refusal(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, spec, {})
    commands = {row["name"]: row for row in doc["opcodes"]}
    assert commands["READ_LIGHT"]["rx_len"] == 3
    assert commands["READ_LIGHT"]["tx_len"] == 4
    assert commands["SET_BRIGHTNESS"]["rx_len"] == 3
    assert commands["SET_BRIGHTNESS"]["tx_len"] == 0
    assert commands["SET_BRIGHTNESS"]["refusal_condition"] == "the lamp timer is locked"
    assert commands["READ_LOG"]["rx_len"] == "var"
    assert set(commands) == {"READ_LIGHT", "SET_BRIGHTNESS", "READ_LOG"}
    assert [row["hex"] for row in doc["reserved_opcodes"]] == ["0x6A"]
    packet, = doc["packet_formats"]
    assert packet["direction"] == "request"
    assert [(row["name"], row["byte_offset"], row["bytes"]) for row in packet["fields"]] == [
        ("command", 0, 1), ("arguments", 1, 2),
    ]


def test_named_command_lifecycle_carries_only_its_current_scoped_rules(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, spec, {})
    commands = {row["name"]: row for row in doc["opcodes"]}
    assert [(row["kind"], row["condition"]) for row in commands["SET_BRIGHTNESS"]["lifecycle"]] == [
        ("apply", "At the next valid latch pulse."),
        ("precedence", "A shutdown request takes priority."),
        ("preserve", "Already latched channel addresses."),
        ("ownership", "Transfer on the latch acknowledgement."),
        ("range", "Only channels enabled by the current mask."),
    ]
    assert [row["kind"] for row in commands["READ_LIGHT"]["lifecycle"]] == ["allocate"]
    assert "lifecycle" not in commands["READ_LOG"]


def test_register_detail_rows_use_own_reset_instead_of_adjacent_message(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l4_regmap, spec)
    regs = {reg["name"]: reg for reg in doc["registers"]}
    assert regs["LAMP_HOURS"]["declared_current_value"] == "0x12"
    assert regs["LAMP_HOURS"].get("reset_value") in (None, "unspecified")
    assert regs["VENT_ATTEMPTS"]["reset_value"] == "0x2"
    assert regs["PANEL_ERRORS"].get("reset_value") in (None, "unspecified")
    assert {claim["value"] for claim in regs["PANEL_ERRORS"]["reset_value_conflicts"]} == {
        "0x4", "0x6",
    }


def test_named_safety_fields_keep_individual_reset_and_delayed_apply(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l4_regmap, spec)
    regs = {reg["name"]: {field["field_name"]: field for field in reg["fields"]}
            for reg in doc["registers"] if reg.get("fields")}
    limit = next(row for row in doc["registers"] if row["name"] == "LAMP_LIMIT")
    assert limit.get("reset_value") in (None, "unspecified")
    ceiling = regs["LAMP_LIMIT"]["CEILING"]
    lock = regs["LAMP_LIMIT"]["LOCK"]
    assert ceiling["reset_value"] == "0x48"
    assert ceiling["write_rule"] == "New ceiling can only decrease."
    assert ceiling["apply_boundary"] == "Before the next latch pulse."
    assert lock["reset_value"] == "0x0"
    assert lock["write_rule"] == "Once set, freezes both limit fields until reset."
    assert "write_rule" not in regs["LAMP_SHADOW"]["CEILING"]
    assert not regs["LAMP_SHADOW"]["CEILING"].get("reset_value")


def test_clock_comparison_and_limits_preserve_nominal_and_transaction_roles(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, spec)
    domains = {row["name"]: row for row in doc["clock_domains"]}
    assert "clk_unused" not in domains
    panel = domains["clk_panel"]
    assert (panel["freq_mhz"], panel["freq_low_mhz"], panel["freq_high_mhz"]) == (8, 6, 10)
    link = domains["clk_link"]
    assert (link["freq_mhz"], link["freq_high_mhz"], link["domain_kind"]) == (None, 2, "primary")
    assert link["per_transaction"]
    lamp = domains["clk_lamp"]
    assert lamp["freq_nominal_mhz"] == 0.5
    assert lamp["frequency_condition"] == "the lamp carrier is enabled"


def test_supply_pair_keeps_return_count_and_refuses_signal_voltage_classes(tmp_path):
    from l21_doc_supply_rail_synth import derive

    source = tmp_path / "input/docs/spec.md"
    source.parent.mkdir(parents=True)
    source.write_text((Path(__file__).parent /
                       "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text())
    rails = {rail["rail"]: rail for rail in derive(tmp_path)["rails"]}
    assert set(rails) == {"LAMP_PWR", "OTHER_GND"}
    lamp = rails["LAMP_PWR"]
    assert (lamp["ground_net"], lamp["pad_count"], lamp["return_pad_count"]) == (
        "LAMP_RTN", 3, 2)


def test_crossing_rows_keep_qualified_endpoints_and_asymmetric_reset_phases(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l8_timing_waveform, spec)
    crossings = {row["signal"]: row for row in doc.get("clock_domain_crossings", [])}
    assert set(crossings) == {"ALERT", "WAKE", "RESET_N"}
    assert crossings["ALERT"]["from_domain"] == "analog latch bank"
    assert crossings["WAKE"]["from_members"] == ["connector input", "analog alert"]
    reset = crossings["RESET_N"]
    assert reset["to_members"] == ["clk_panel", "clk_lamp"]
    assert (reset["assertion"], reset["release"]) == (
        "Asynchronous", "Synchronous per destination")


def test_crc_parameter_clause_survives_a_check_vector_on_the_same_line(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, spec, {})
    assert doc["crc_parameters"]["xorout_hex"] == "0x6982"


def test_crc_result_after_final_xor_does_not_declare_a_parameter(tmp_path):
    spec = ("CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51; "
            "the worked result after final XOR = 0xEAE4.")
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, spec, {})
    assert doc["crc_parameters"]["xorout_hex"] != "0xEAE4"


def test_named_memory_lifecycle_table_binds_to_packed_array_geometry(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l9_integration_spec, spec, {})
    memories = {row["name"]: row for row in doc["memories"]}
    history = memories["lamp_history_mem"]
    assert (history["depth"], history["width"]) == (12, 10)
    assert (history["implementation"], history["read_latency_cycles"]) == ("latch-based", 1)
    assert (history["read_timing"], history["read_clock"]) == ("registered", "clk_lamp")
    assert "implementation" not in memories["lamp_debug_mem"]


def test_selected_package_prose_preserves_independent_lead_and_die_pad_totals(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    doc = _emit(tmp_path, producer.gen_l1_datasheet, spec)
    package = doc["package_info"]
    assert (package["package_type"], package["pin_count"], package["die_pad_count"]) == (
        "QFN", 28, 31)
    assert package["body_dimensions_mm"] == [5, 6]
    alternative, = package["alternatives"]
    assert (alternative["pin_count"], alternative["body_dimensions_mm"]) == (36, [6, 6])


def test_directional_comparator_labels_bind_and_ambiguous_rows_stay_unmeasured(tmp_path):
    from analog_real_corner_sweep import l5_block_specs
    from flow_native_analog import declared_spec_checks

    rows = [
        {"name": "Rising comparator threshold at daylight_node", "target": 1.35, "unit": "V"},
        {"name": "Falling comparator threshold at daylight_node", "target": 1.12, "unit": "V"},
        {"name": "Comparator trip time at alarm_node (falling)", "max": 9, "unit": "ns"},
        {"name": "Comparator trip time for either node or transition", "max": 14, "unit": "ns"},
    ]
    _emit(tmp_path, producer.gen_l5_adi_spec, comparator_document(rows))
    bound = l5_block_specs(tmp_path, "water_monitor", "comparator")
    assert {name: row["value"] for name, row in bound.items()} == {
        "comparator_threshold__daylight_node__rising": 1.35,
        "comparator_threshold__daylight_node__falling": 1.12,
        "comparator_trip_time__alarm_node__falling": 9,
    }
    checks = {row["name"]: row for row in declared_spec_checks(tmp_path)}
    assert all(row["status"] == "NOT_MEASURED" for row in checks.values())
    assert "unbound" in checks[rows[-1]["name"]]["reason"]


def test_l12_opcode_only_does_not_create_a_transport_sequence(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    spec = spec.split("## SET_BRIGHTNESS sequence")[0]
    l3 = _emit(tmp_path / "commands", producer.gen_l3_cmd_protocol, spec, {})
    l12 = _emit(tmp_path / "behavior", producer.gen_l12_behavioral, spec, l3)
    assert l12["behavioral_sequences"] == []
    assert l12["no_behavioral_sequences_in_input"]


def test_l12_uses_only_documented_steps_for_a_no_reply_command(tmp_path):
    spec = (Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md").read_text()
    l3 = _emit(tmp_path / "commands", producer.gen_l3_cmd_protocol, spec, {})
    l12 = _emit(tmp_path / "behavior", producer.gen_l12_behavioral, spec, l3)
    sequence, = l12["behavioral_sequences"]
    assert sequence["command"] == "SET_BRIGHTNESS"
    assert sequence["reply_policy"] == "none"
    assert [step["action"] for step in sequence["steps"]] == [
        "Assert the panel chip select.",
        "Write the brightness command and one setting byte.",
        "Deassert the panel chip select.",
    ]
    assert all("latency_us" not in step and "next_state" not in step
               for step in sequence["steps"])


def test_register_codes_keep_explicit_binary_radix_and_inline_meanings(tmp_path):
    fixture = Path(__file__).parent / "fixtures/phase1_typed_fields/register_code_formats.md"
    spec = fixture.read_text()
    doc = _emit(tmp_path, producer.gen_l4_regmap, spec)
    fields = {reg["name"]: reg["fields"][0] for reg in doc["registers"] if reg.get("fields")}
    assert fields["VENT_STATUS"]["enumerated_values"] == [
        {"code": "0b0000", "meaning": "Closed"},
        {"code": "0b0010", "meaning": "Half open"},
        {"code": "0b1000", "meaning": "Fully open"},
    ]
    assert [row["meaning"] for row in fields["SHADE_CFG"]["enumerated_values"]] == [
        "Manual control", "Automatic glare control",
    ]
    assert not fields["LAMP_CFG3"].get("enumerated_values")


def test_scoped_lifecycle_rules_stay_on_their_fields_states_and_sequences(tmp_path):
    fixture = Path(__file__).parent / "fixtures/phase1_typed_fields/greenhouse_panel.md"
    spec = fixture.read_text()
    l4 = _emit(tmp_path / "registers", producer.gen_l4_regmap, spec)
    regs = {reg["name"]: reg["fields"][0] for reg in l4["registers"] if reg.get("fields")}
    assert regs["LAMP_CFG0"]["apply_boundary"] == "At the first latch boundary."
    assert [row["kind"] for row in regs["LAMP_CFG0"]["lifecycle"]] == ["preserve"]
    assert "lifecycle" not in regs["LAMP_CFG1"]

    l6 = _emit(tmp_path / "control", producer.gen_l6_control_logic, spec)
    states = {state["name"]: state for state in l6["fsm_states"]}
    assert [row["condition"] for row in states["APPLY_LAMP"]["lifecycle"]] == [
        "Commit on latch acknowledgement"]
    assert "lifecycle" not in states["FINISH_LAMP"]

    l3 = _emit(tmp_path / "commands", producer.gen_l3_cmd_protocol, spec, {})
    l12 = _emit(tmp_path / "behavior", producer.gen_l12_behavioral, spec, l3)
    command = next(row for row in l3["opcodes"] if row["name"] == "SET_BRIGHTNESS")
    sequence, = l12["behavioral_sequences"]
    assert sequence["lifecycle"] == command["lifecycle"]


def test_clock_frequency_fill_keeps_upper_only_and_conditional_periods_open(tmp_path):
    import l8_doc_clock_freq_synth as clock_filler

    spec = """
## Active clocks

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_steady | 8 MHz | external pad STEADY_CLK |
| clk_link | up to 2 MHz | externally driven per transaction |
| clk_lamp | nominal 500 kHz when the lamp carrier is enabled | gated internal clock |
"""
    _emit(tmp_path, producer.gen_l8_timing_waveform, spec)
    clock_filler.main([str(tmp_path), "--apply"])
    path = tmp_path / "phase1/generated_docs/L8_RTL_CONSTANTS.json"
    doc = json.loads(path.read_text())
    domains = {row["name"]: row for row in doc["clock_domains"]}
    assert domains["clk_steady"]["freq_mhz"] == 8
    assert not doc.get("clock_mhz")
    for name in ("clk_link", "clk_lamp"):
        assert all(domains[name].get(key) is None for key in ("freq_hz", "freq_mhz", "period_ns"))
