"""Explicit command rows supply request-side facts to L3."""
import json

import pytest

import phase1_doc_one_shot_runner as producer


def _table(headers, *rows):
    delimiter = " | ".join("---" for _ in headers.split("|"))
    return "\n".join([f"| {headers} |", f"| {delimiter} |", *(f"| {row} |" for row in rows)])


def _l3(project, docs):
    return json.loads(producer.gen_l3_cmd_protocol(project, docs, {}).path.read_text())


@pytest.mark.parametrize("suffix", ["", " | Description", " | Notes"])
def test_command_record_keeps_exact_request_length_without_reply(tmp_path, suffix):
    header = "Command | Request Opcode | Request Length" + suffix
    row = "`FETCH_DATA` | `0x9a` | 1000000"
    if suffix:
        row += " | Response opcode 0xEF is forbidden."
    result = _l3(tmp_path, {"spec.md": _table(header, row)})
    command, = result["opcodes"]
    assert (command["name"], command["hex"], command["rx_len"]) == ("FETCH_DATA", "0x9A", 1000000)
    assert command.get("response_opcode_hex") is None
    assert not command.get("response_payload_template")


@pytest.mark.parametrize(("headers", "row"), [
    ("Command | Request Opcode | Request Length", "FETCH_DATA | 0x9A | 0"),
    ("Command | Request Opcode | Request Length", "FETCH_DATA | 0x9A | 02"),
    ("Command | Request Opcode | Opcode | Request Length", "FETCH_DATA | 0x9A | unspecified | 3"),
    ("Command | Request Opcode | Request Length | Unknown", "FETCH_DATA | 0x9A | 3 | 1"),
    ("Command | Request Opcode | Request Length | Status", "DEBUG_MODE | 0xFE | 3 | Forbidden"),
])
def test_invalid_command_record_yields_no_typed_claim(tmp_path, headers, row):
    result = _l3(tmp_path, {"spec.md": _table(headers, row)})
    assert not result["opcodes"]
    assert not result.get("command_source_conflicts")


@pytest.mark.parametrize("second", ["FETCH_DATA | 0x9A | 3", "FETCH_DATA | 0x9B | 4"])
def test_duplicate_command_identity_keeps_both_sources(tmp_path, second):
    header = "Command | Request Opcode | Request Length"
    docs = {"one.md": _table(header, "FETCH_DATA | 0x9A | 3"),
            "two.md": _table(header, second)}
    result = _l3(tmp_path, docs)
    assert not result["opcodes"]
    claim = result["command_source_conflicts"]["0x9A"]
    assert {row["evidence"] for row in claim} == {
        "input/docs/one.md:line 3", "input/docs/two.md:line 3",
    }


def test_valid_competing_opcode_cells_are_unresolved(tmp_path):
    table = _table("Command | Request Opcode | Opcode | Request Length",
                   "FETCH_DATA | 0x9A | 0x9A | 3")
    result = _l3(tmp_path, {"spec.md": table})
    assert not result["opcodes"]
    claim, = result["command_source_conflicts"]["0x9A"]
    assert claim["competing_cells"]["opcode"] == [
        ["request opcode", "0x9A"], ["opcode", "0x9A"],
    ]


def test_request_only_command_creates_no_reply_expectation(tmp_path):
    docs = {"spec.md": _table("Command | Request Opcode | Request Length", "FETCH_DATA | 0x9A | 3")}
    l3 = _l3(tmp_path, docs)
    l10 = json.loads(producer.gen_l10_test_cases(tmp_path, docs, l3).path.read_text())
    l12 = json.loads(producer.gen_l12_behavioral(tmp_path, docs, l3).path.read_text())
    assert l3["opcodes"][0]["rx_len"] == 3
    assert "send_fetch_data_happy" not in json.dumps(l10)
    assert "sequence_fetch_data" not in json.dumps(l12)


def test_conflicting_legacy_request_length_reports_both_sources(tmp_path):
    docs = {"command_protocol.txt": "Command table\n1 1 0 9A FETCH_DATA\n",
            "spec.md": _table("Command | Request Opcode | Request Length", "FETCH_DATA | 0x9A | 3")}
    result = _l3(tmp_path, docs)
    assert {row["evidence"] for row in result["command_source_conflicts"]["0x9A"]} == {
        "input/docs/command_protocol.txt", "input/docs/spec.md:line 3",
    }


@pytest.mark.parametrize("notes", ["", " | CRC polynomial 0x8005; CRC init 0xFF; payload format: 3 bytes"])
def test_request_record_supplies_no_payload_or_crc_contract(tmp_path, notes):
    header = "Command | Request Opcode | Request Length" + (" | Notes" if notes else "")
    result = _l3(tmp_path, {"spec.md": _table(header, "FETCH_DATA | 0x9A | 3" + notes)})
    assert result["opcodes"][0]["rx_len"] == 3
    assert result["payload_semantics"] is None
    assert result["no_payload_semantics_in_input"] is True
    assert result["crc_parameters"] is None
