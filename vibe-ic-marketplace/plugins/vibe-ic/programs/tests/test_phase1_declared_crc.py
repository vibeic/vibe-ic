"""CRC and dispatch values are owned by explicitly typed tables."""
import json
from pathlib import Path

import pytest

import phase1_doc_one_shot_runner as producer

CRC = "\n| CRC Parameter | Value |\n| --- | --- |\n"
DISPATCH = "\n| Opcode | Dispatch Status | Rx Length | Tx Length | Reply Policy |\n|---|---|---|---|---|\n"


@pytest.mark.parametrize("text", [
    "The CRC uses a normal polynomial of 0x8005.",
    "Never use reflected polynomial 0xA001.",
    "The final XOR is 0x1234.",
    "Do not use final XOR 0xFFFF.",
    "Initial CRC is 0x0000.",
    "Opcode 0xFE is reserved.",
    "Never dispatch TEST with opcode 0xFE.",
    "The reply is 2 bytes.",
    "The request is 3 bytes.",
    "The command produces no reply.",
])
def test_prose_creates_no_structured_crc_or_dispatch(text):
    assert producer._declared_crc_dispatch({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize("text", [
    CRC + "| Final XOR | do not use 0xFFFF |",
    CRC + "| Not final XOR | 0xFFFF |",
    CRC + "| Final XOR | 2 cycles |",
    CRC + "| Final XOR` | `0xFFFF |",
    DISPATCH + "| 0x21` | active | `4 | 0 | |",
    CRC + "| Reflected Polynomial | 0x00 or 0x01 |",
    CRC + "| Reserved | 0x1234 |",
    CRC + "| NC | 0x1234 |",
    DISPATCH + "| 0x21 | invalid status | 4 | 0 | |",
    DISPATCH + "| reserved 0x21 | active | 4 | 0 | |",
    DISPATCH + "| 0x21 | active | 2 cycles | 2 or 4 bytes | |",
    DISPATCH + "| 0x21 | active | | | shall not reply |",
])
def test_invalid_columns_do_not_bind_values(text):
    assert producer._declared_crc_dispatch({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize("table", [
    "<!--" + CRC + "| Final XOR | 0x1234 |\n-->",
    "```md" + CRC + "| Final XOR | 0x1234 |\n```",
    "\n| CRC Parameter | Value |\n| --- | --- | --- |\n| Final XOR | 0x1234 |",
])
def test_crc_requires_visible_table_with_matching_separator(table):
    assert producer._declared_crc_dispatch({"spec.md": table}) == ({}, {}, {})


def _l3(project, docs):
    return json.loads(producer.gen_l3_cmd_protocol(project, docs, {}).path.read_text())


def test_reviewed_negative_final_xor_remains_source_text(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "probe-crc-3865.md"
    crc = _l3(tmp_path, {"spec.md": fixture.read_text()})["crc_parameters"]
    assert crc["polynomial_hex"] == "0x1021"
    assert crc["xorout_hex"] == "0x00"


def test_explicit_crc_orientation_and_final_xor(tmp_path):
    crc = _l3(tmp_path, {"spec.md": CRC + """| Reflected Polynomial | 0xA001 |
| Final XOR | 0x6982 |
"""})["crc_parameters"]
    assert crc["polynomial_hex"] == "0x8005"
    assert crc["polynomial_reflected_hex"] == "0xA001"
    assert crc["xorout_hex"] == "0x6982"


def test_conflicting_final_xor_is_unresolved(tmp_path):
    crc = _l3(tmp_path, {"spec.md": CRC + """| Forward Polynomial | 0x1021 |
| Final XOR | 0xAAAA |
| Final XOR | 0xBBBB |
"""})["crc_parameters"]
    assert crc["xorout_hex"] is None
    assert {row["value"] for row in crc["source_conflicts"]["xorout_hex"]} == {"0xAAAA", "0xBBBB"}


def test_dispatch_preserves_lengths_and_no_reply(tmp_path):
    source = """Command table
01 1 0 21 WRITE_WORD
01 1 0 FE DEBUG
""" + DISPATCH + """| 0x21 | active | 4 | 0 | no reply |
| 0xFE | reserved | 1 | 0 | |
"""
    docs = {"command_protocol.txt": source}
    l3 = _l3(tmp_path, docs)
    active, = l3["opcodes"]
    assert (active["hex"], active["rx_len"], active["tx_len"]) == ("0x21", 4, 0)
    assert active["response_opcode_hex"] is None
    assert active["response_payload_template"] == []
    assert l3["reserved_dispatch_opcodes"][0]["hex"] == "0xFE"
    l10 = json.loads(producer.gen_l10_test_cases(tmp_path, docs, l3).path.read_text())
    cases = [case for case in l10["test_cases"] if case.get("opcode_hex")]
    assert all(case["opcode_hex"] == "0x21" and "replies" not in case["expected"] for case in cases)


def test_silent_dispatch_boundary_cases_expect_no_reply(tmp_path):
    l3 = {"addr_max": "0x10", "len_max": "0x20", "opcodes": [{
        "hex": "0x22", "name": "SET_FLAG", "reply_policy": "none",
    }]}
    result = producer.gen_l10_test_cases(tmp_path, {}, l3)
    cases = json.loads(result.path.read_text())["test_cases"]
    boundaries = [c for c in cases if c.get("polarity") == "positive_boundary"]
    assert len(boundaries) == 2
    assert all(case["expected"].startswith("DUT silent") for case in boundaries)


def test_crc_and_dispatch_use_complete_code_spans():
    crc, dispatch, _ = producer._declared_crc_dispatch({"spec.md": """
| CRC parameter | Value |
|---|---|
| ` Final XOR ` | ` 0xA5 ` |

| Opcode | Request length | Dispatch status |
|---|---|---|
| ` 0x21 ` | ` 2 bytes ` | active |
| 0xFD | 1 byte | `forbidden |
"""})
    assert crc["xorout_hex"][0]["value"] == "0xA5"
    assert dispatch["0x21"][0]["rx_len"] == 2
    assert "0xFD" not in dispatch


def test_markdown_italics_do_not_supply_typed_cells():
    assert producer._declared_crc_dispatch(
        {"spec.md": CRC + "| Final XOR | _0xFFFF_ |"}
    ) == ({}, {}, {})


def test_table_crc_does_not_claim_unspecified_wire_behavior(tmp_path):
    crc = _l3(tmp_path, {"spec.md": CRC + "| Forward Polynomial | 0x1021 |"})["crc_parameters"]
    assert crc["polynomial_hex"] == "0x1021"
    assert crc["polynomial_reflected_hex"] == "0x8408"
    assert crc.get("bit_order") is None
    assert crc.get("xorout_hex") is None
    assert crc.get("residue_check_hex") is None
    assert crc.get("reset_at_break") is None


def test_prohibited_crc_table_values_remain_source_text():
    text = """
| CRC Parameter | Value | Status | Description |
|---|---|---|---|
| Final XOR | 0xFFFF | forbidden | |
| Forward Polynomial | 0x1021 | prohibited | Do not use this value |
| Reflected Polynomial | 0xA001 | active | Approved polynomial |
"""
    crc, dispatch, reserved = producer._declared_crc_dispatch({"spec.md": text})
    assert set(crc) == {"polynomial_reflected_hex"}
    assert not dispatch
    assert not reserved


@pytest.mark.parametrize("text", [
    "| CRC Parameter | Value | Applies when |\n|---|---|---|\n| Final XOR | 0x1234 | factory |",
    "| Opcode | Request Length | Mode |\n|---|---|---|\n| 0x21 | 4 | factory |",
    DISPATCH + "| 0x21 | active | 4 bytes | 2 or 3 bytes | |",
    "\n".join("    " + row for row in (CRC + "| Final XOR | 0x1234 |").splitlines()),
])
def test_crc_dispatch_requires_closed_visible_tables_with_valid_cells(text):
    assert producer._declared_crc_dispatch({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize("description", ["", "Approved value.", "Do not use this value."])
def test_crc_description_without_status_is_inert(description):
    text = "| CRC Parameter | Value | Description |\n|---|---|---|\n"
    text += f"| Final XOR | 0xA5 | {description} |\n"
    crc, _, _ = producer._declared_crc_dispatch({"spec.md": text})
    claim, = crc["xorout_hex"]
    assert claim["value"] == "0xA5"


@pytest.mark.parametrize("length, policy", [
    ("garbage", ""), ("02", ""), ("2", "maybe later"),
])
def test_invalid_reserved_dispatch_does_not_exclude(length, policy):
    text = DISPATCH + "| 0x21 | active | 2 | | |\n"
    text += f"| 0x21 | reserved | {length} | | {policy} |\n"
    _, dispatch, reserved = producer._declared_crc_dispatch({"spec.md": text})
    assert dispatch["0x21"][0]["rx_len"] == 2
    assert not reserved


def test_dispatch_request_length_accepts_large_values_and_rejects_zero():
    text = DISPATCH + "| 0x21 | active | 1000000 bytes | 0 | no reply |\n"
    text += "| 0x22 | active | 0 bytes | 0 | no reply |\n"
    _, dispatch, _ = producer._declared_crc_dispatch({"spec.md": text})
    assert set(dispatch) == {"0x21"}
    assert dispatch["0x21"][0]["rx_len"] == 1000000


def test_dispatch_reply_length_does_not_expand_a_payload_without_source(tmp_path):
    text = "Command table\n01 1 0 21 READ_WORD\n" + DISPATCH
    text += "| 0x21 | active | 1 | 1000000 bytes | |\n"
    opcode, = _l3(tmp_path, {"command_protocol.txt": text})["opcodes"]
    assert opcode["tx_len"] == 1000000
    assert opcode["response_payload_template"] == []


@pytest.mark.parametrize("prefix, suffix, separator", [
    ("\x60\x60\x60\x60md\n\x60\x60\x60\n", "\n\x60\x60\x60\x60", "|---|---|"),
    ("~~~~md\n~~~~still literal\n", "\n~~~~", "|---|---|"),
    ("<pre>\n", "\n</pre>", "|---|---|"),
    ("", "", "|===|===|"),
])
def test_crc_tables_require_real_markdown_blocks(prefix, suffix, separator):
    text = f"{prefix}| CRC Parameter | Value |\n{separator}\n| Final XOR | 0x0123 |{suffix}"
    assert producer._declared_crc_dispatch({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize(("headers", "cells", "role", "column_cells"), [
    ("CRC Parameter | Value | Value", "Final XOR | 0xA5 | 0x5A", "value",
     [["value", "0xA5"], ["value", "0x5A"]]),
    ("Opcode | Rx Length | Request Length", "0x21 | 2 | 2", "rx_len",
     [["rx length", "2"], ["request length", "2"]]),
    ("Opcode | Reserved Opcode | Request Length", "0x21 | 0x42 | 2", "opcode",
     [["opcode", "0x21"], ["reserved opcode", "0x42"]]),
    ("Opcode | Dispatch Status | Status", "0x21 | active | reserved", "status",
     [["dispatch status", "active"], ["status", "reserved"]]),
])
def test_duplicate_typed_columns_keep_both_cells(tmp_path, headers, cells, role, column_cells):
    separator = " | ".join("---" for _ in headers.split("|"))
    text = f"| {headers} |\n| {separator} |\n| {cells} |\n"
    l3 = _l3(tmp_path, {"spec.md": text})
    conflicts = l3["crc_parameters"]["source_conflicts"] if role == "value" else l3["dispatch_source_conflicts"]
    claims = next(iter(conflicts.values()))
    assert claims[0]["competing_cells"][role] == column_cells
    assert claims[0]["quote"] == f"| {cells} |"
    assert not l3["opcodes"]
    assert not l3.get("reserved_dispatch_opcodes")


@pytest.mark.parametrize("description", ["Approved polynomial.", "Do not use this value."])
def test_crc_description_is_carried_without_affecting_typed_status(description):
    text = f"""| CRC Parameter | Value | Status | Description |
|---|---|---|---|
| Final XOR | 0xA5 | active | {description} |
"""
    crc, _, _ = producer._declared_crc_dispatch({"spec.md": text})
    claim, = crc["xorout_hex"]
    assert claim["value"] == "0xA5"
    assert claim["quote"].endswith(f"| {description} |")


@pytest.mark.parametrize("orientation, field", [
    ("Forward", "polynomial_hex"),
    ("Reflected", "polynomial_reflected_hex"),
])
def test_crc_polynomial_wider_than_declared_width_is_a_conflict(tmp_path, orientation, field):
    text = CRC + f"| Width | 8 bits |\n| {orientation} Polynomial | 0x100 |\n"
    crc = _l3(tmp_path, {"spec.md": text})["crc_parameters"]
    assert crc["polynomial_hex"] is None
    assert crc["polynomial_reflected_hex"] is None
    assert {row["value"] for row in crc["source_conflicts"][field]} == {8, "0x100"}


def test_explicit_crc_width_binds_the_polynomial_pair(tmp_path):
    text = CRC + "| Width | 12 bits |\n| Forward Polynomial | 0x07 |\n| Reflected Polynomial | 0xE00 |\n"
    crc = _l3(tmp_path, {"spec.md": text})["crc_parameters"]
    assert crc["polynomial_hex"] == "0x07"
    assert crc["polynomial_reflected_hex"] == "0xE00"


def test_crc_description_does_not_supply_legacy_crc_configuration(tmp_path):
    text = """| CRC Parameter | Value | Status | Description |
|---|---|---|---|
| Final XOR | 0xA5 | active | Never use the legacy polynomial 0x8005 and initial value 0xFF. |
"""
    crc = _l3(tmp_path, {"spec.md": text})["crc_parameters"]
    assert crc["xorout_hex"] == "0xA5"
    assert crc["polynomial_hex"] is None
    assert crc["init_hex"] is None
    assert crc["bit_order"] is None


@pytest.mark.parametrize(("header", "row"), [
    ("CRC Parameter | Value | Value", "Final XOR | 0xA5 | undefined"),
    ("CRC Parameter | CRC Parameter | Value", "Final XOR | unknown | 0xA5"),
    ("Opcode | Rx Length | Request Length", "0x21 | 2 | 02"),
    ("Opcode | Rx Length | Request Length", "0x21 | 2 | "),
    ("Opcode | Dispatch Status | Status", "0x21 | active | mystery"),
    ("Opcode | Reserved Opcode | Request Length", "0x21 | 0x42 | undefined"),
])
def test_invalid_typed_cell_cannot_create_competing_role_conflict(header, row):
    delimiter = " | ".join("---" for _ in header.split("|"))
    text = f"| {header} |\n| {delimiter} |\n| {row} |\n"
    assert producer._declared_crc_dispatch({"spec.md": text}) == ({}, {}, {})


def test_final_xor_must_fit_declared_crc_width(tmp_path):
    text = CRC + "| Width | 8 bits |\n| Final XOR | 0x100 |\n"
    crc = _l3(tmp_path, {"spec.md": text})["crc_parameters"]
    assert crc["xorout_hex"] is None
    assert {row["value"] for row in crc["source_conflicts"]["xorout_hex"]} == {8, "0x100"}


@pytest.mark.parametrize("description", ["", "Required.", "Reserved, do not use this opcode."])
def test_dispatch_description_presence_is_inert(description):
    text = f"""| Opcode | Rx Length | Description |
| --- | --- | --- |
| 0x21 | 2 bytes | {description} |
"""
    _, dispatch, reserved = producer._declared_crc_dispatch({"spec.md": text})
    assert dispatch["0x21"][0]["rx_len"] == 2
    assert not reserved


@pytest.mark.parametrize("description", [
    "Read status",
    "Legacy polynomial 0x8005 and initial value 0xFF.",
])
def test_dispatch_description_does_not_supply_legacy_crc_configuration(tmp_path, description):
    text = f"""| Opcode | Rx Length | Description |
| --- | --- | --- |
| 0x21 | 2 bytes | {description} |
"""
    assert _l3(tmp_path, {"spec.md": text})["crc_parameters"] is None
