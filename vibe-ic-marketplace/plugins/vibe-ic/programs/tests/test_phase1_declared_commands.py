"""Command roles come from explicit columns and keep their source limits."""
import json
from pathlib import Path

import pytest

import phase1_doc_one_shot_runner as producer


COMMANDS = """# Protocol

| Command | Request Opcode | Request Length | Reply Policy | Response Opcode |
| --- | --- | --- | --- | --- |
"""


def _docs(project, text):
    docs = {"spec.md": text}
    l3 = json.loads(producer.gen_l3_cmd_protocol(project, docs, {}).path.read_text())
    l10 = json.loads(producer.gen_l10_test_cases(project, docs, l3).path.read_text())
    l12 = json.loads(producer.gen_l12_behavioral(project, docs, l3).path.read_text())
    return l3, l10, l12


@pytest.mark.parametrize("text", [
    "Implement FETCH_DATA (opcode 0x21). The response opcode is 0xB1.",
    "The request opcode for FETCH_DATA is 0x21 and its response opcode is 0xB1.",
    "The request opcode for READ_STATUS is 0x21 but its response opcode is not 0xA4.",
    "DEBUG_MODE (opcode 0xFE) shall not be implemented.",
    "Opcode 0xFA is reserved and must never be dispatched.",
    "The test command should wait for 2 cycles.",
    "The reply opcode is not 0xA4.",
    "READ_LINE returns the latched line as one packet at offset 2.",
    "Packet offset 7 is not used.",
    "SET_FLAG produces no reply.",
    "The request length is 4 bytes.",
    "Request offset 7 is reserved.",
])
def test_prose_creates_no_new_wire_claim(text):
    claims, _, _ = producer._declared_wire_commands({"spec.md": text})
    assert not claims
    assert not producer._declared_packet_formats({"spec.md": text}, [{"name": "READ_LINE"}])


@pytest.mark.parametrize("prefix, suffix", [
    ("<!--\n", "\n-->"),
    ("```md\n", "\n```"),
    ("", ""),
])
def test_wire_tables_need_visible_rows_and_aligned_separator(prefix, suffix):
    separator = "| --- | --- | --- | --- | --- |" if prefix else "| --- | --- |"
    command = (
        f"{prefix}| Command | Request Opcode | Request Length | Reply Policy | Response Opcode |\n"
        f"{separator}\n| READ_LINE | 0x0C | 1 | | 0x8C |{suffix}"
    )
    packet = (
        f"{prefix}| Packet | Command | Direction | Field | Byte Range |\n"
        f"{separator}\n| line | READ_LINE | response | payload | 0-2 |{suffix}"
    )
    assert producer._declared_wire_commands({"spec.md": command}) == ({}, {}, {})
    assert not producer._declared_packet_formats({"spec.md": packet}, [{"name": "READ_LINE"}])


@pytest.mark.parametrize(("row", "key"), [
    ("| Reserved | 0x22 | 2 | none | |", "0x22"),
    ("| NC | 0x22 | 2 | none | |", "0x22"),
    ("| DIAG | 0x22 | 2 | Forbidden | |", "0x22"),
    ("| DIAG | 0x22 | 2 | Unused | |", "0x22"),
    ("| DIAG | 0x22 | 2 | Prohibited | |", "0x22"),
    ("| READ | 0x22 | 2 cycles | none | |", "0x22"),
    ("| READ | 0x22 | 2 bytes or 4 bytes | none | |", "0x22"),
    ("| READ | 0x22 | 2 | not replying | |", "0x22"),
    ("| READ | 0x22 | 2 | | shall not use 0xEF |", "0x22"),
    ("| READ | opcode 0x22 | 2 | | |", "0x22"),
])
def test_closed_command_columns(row, key):
    claimed, _, _ = producer._declared_wire_commands({"spec.md": COMMANDS + row})
    assert key not in claimed


def test_explicit_response_length_exclusion_and_no_reply(tmp_path):
    text = COMMANDS + """| READ_STATUS | 0x21 | 2 | | 0xA4 |
| SET_FLAG | 0x22 | 1 | No reply | |
| DIAG | 0xFE | 1 | Forbidden | |
"""
    l3, l10, l12 = _docs(tmp_path, text)
    ops = {op["hex"]: op for op in l3["opcodes"]}
    assert set(ops) == {"0x21", "0x22"}
    assert ops["0x21"]["response_opcode_hex"] == "0xA4"
    assert ops["0x21"]["rx_len"] == 2
    assert ops["0x21"]["response_payload_template"] == []
    assert not any(case["kind"] == "pre_wake_false" for case in l10["test_cases"])
    assert ops["0x22"]["rx_len"] == 1
    assert ops["0x22"]["reply_policy"] == "none"
    assert ops["0x22"]["response_payload_template"] == []
    assert not any(case.get("opcode_hex") == "0xFE" for case in l10["test_cases"])
    assert not any("DUT replies" in case["expected"] for case in l10["test_cases"]
                   if case.get("opcode_hex") == "0x22")
    assert not any("0xFE" in str(seq) or "0x22" in str(seq) for seq in l12["behavioral_sequences"])


def test_conflicting_dispatch_is_not_a_positive_case(tmp_path):
    text = COMMANDS + """| READ_STATUS | 0x21 | 2 | No reply | |
| READ_STATUS | 0x21 | 4 | | 0xA4 |
"""
    l3, l10, _ = _docs(tmp_path, text)
    assert not l3["opcodes"]
    declarations = l3["opcode_conflicts"]["0x21"]["declarations"]
    assert {row["rx_len"] for row in declarations} == {2, 4}
    assert not any(case.get("opcode_hex") == "0x21" for case in l10["test_cases"])


def test_packet_fields_are_bound_and_ordered(tmp_path):
    text = COMMANDS + """| READ_LINE | 0x0C | 1 | | 0x8C |

| Packet | Command | Direction | Field | Byte Range |
| --- | --- | --- | --- | --- |
| line | READ_LINE | response | crc16 | 771-772 |
| line | READ_LINE | response | header | 0-2 |
| line | READ_LINE | response | payload | 3-770 |
| line | READ_LINE | response | Reserved | 773 |
| line | NOT_THIS | response | other | 773 |
"""
    l3, _, _ = _docs(tmp_path, text)
    packet, = l3["packet_formats"]
    assert packet["command"] == "READ_LINE"
    assert [(field["name"], field["byte_offset"], field["bytes"]) for field in packet["fields"]] == [
        ("header", 0, 3), ("payload", 3, 768), ("crc16", 771, 2)]


@pytest.mark.parametrize("name", ["no-tables.md", "probe-negation-3865.md", "probe-reserved-3865.md", "probe-dispatch-3865.md"])
def test_original_review_probes_never_schedule_debug(tmp_path, name):
    source = (Path(__file__).parent / "fixtures" / name).read_text()
    l3, l10, l12 = _docs(tmp_path, source)
    assert not any(op.get("hex") == "0xFE" for op in l3["opcodes"])
    assert not any(case.get("opcode_hex") == "0xFE" for case in l10["test_cases"])
    assert not any("0xFE" in str(seq) for seq in l12["behavioral_sequences"])


@pytest.mark.parametrize("name", ["no-tables.md", "probe-negation-3865.md"])
def test_original_prose_probes_do_not_introduce_typed_commands(tmp_path, name):
    source = (Path(__file__).parent / "fixtures" / name).read_text()
    assert "0xA4" in source
    l3, l10, l12 = _docs(tmp_path, source)
    assert not l3["opcodes"]
    assert not l10["test_cases"]
    assert not l12["behavioral_sequences"]
    assert "reserved_opcodes" not in l3


def test_unmatched_markdown_quotes_do_not_create_command():
    text = COMMANDS + "| READ_STATUS` | `0x21 | 2 | No reply | |"
    assert producer._declared_wire_commands({"spec.md": text}) == ({}, {}, {})


def test_generic_dispatch_probe_records_conflict_without_enabling_commands(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "probe-dispatch-3865.md"
    original = fixture.read_text()
    l3, l10, _ = _docs(tmp_path, original)
    assert not l3["opcodes"]
    assert not l10["test_cases"]
    assert "reserved_opcodes" not in l3

    # The same conflict expressed using dedicated columns has two witnesses.
    typed = """| Command | Request Opcode | Request Length | Reply Length | Reply Policy |
|---|---|---|---|---|
| READ_STATUS | 0x21 | 2 | 1 | |
| READ_STATUS | 0x21 | 4 | | none |
"""
    l3, l10, _ = _docs(tmp_path, typed)
    rows = l3["opcode_conflicts"]["0x21"]["declarations"]
    assert {row["rx_len"] for row in rows} == {2, 4}
    assert {row["tx_len"] for row in rows} == {0, 1}
    assert all(case.get("opcode_hex") not in {"0x21", "0xFE"} for case in l10["test_cases"])


def test_silent_command_boundary_cases_expect_no_reply(tmp_path):
    l3 = {"addr_max": "0x10", "len_max": "0x20", "opcodes": [{
        "hex": "0x22", "name": "SET_FLAG", "reply_policy": "none",
        "extraction_strategy": "declared_wire_command",
    }]}
    result = producer.gen_l10_test_cases(tmp_path, {}, l3)
    cases = json.loads(result.path.read_text())["test_cases"]
    boundaries = [c for c in cases if c.get("polarity") == "positive_boundary"]
    assert len(boundaries) == 2
    assert all(case["expected"].startswith("DUT silent") for case in boundaries)


def test_wire_columns_normalize_whole_code_spans_without_admitting_malformed_policy():
    text = COMMANDS + """| ` READ_STATUS ` | ` 0x21 ` | ` 2 ` | | ` 0xA4 ` |
| DEBUG | 0xFE | 1 | `Forbidden | |
| DIAG | 0xFD | 1 | **Forbidden** | |
"""
    claims, _, _ = producer._declared_wire_commands({"spec.md": text})
    claim, = claims["0x21"]
    assert (claim["rx_len"], claim["response_opcode_hex"]) == (2, "0xA4")
    assert set(claims) == {"0x21"}


def test_markdown_italics_do_not_supply_typed_cells():
    text = COMMANDS + "| READ_STATUS | 0x21 | _2 bytes_ | No reply | |"
    claims, _, _ = producer._declared_wire_commands({"spec.md": text})
    assert not claims


@pytest.mark.parametrize(("name", "valid"), [
    ("_X_", False), ("*X*", False), ("__X__", False), ("~X~", False),
    ("_X", False), ("X_Y", True), ("X_Y[3:0]", False),
    ("X__Y__Z", True),
])
def test_command_and_packet_names_use_identifier_grammar(name, valid):
    text = COMMANDS + f"| {name} | 0x21 | 2 | No reply | |"
    claims, _, _ = producer._declared_wire_commands({"spec.md": text})
    assert [claim["name"] for claim in claims.get("0x21", [])] == ([name] if valid else [])

    packets = producer._declared_packet_formats({"spec.md": f"""
| Packet | Command | Direction | Field | Byte Offset |
|---|---|---|---|---|
| {name} | RUN | request | value | 0 |
| write | {name} | request | value | 1 |
| read | RUN | request | {name} | 2 |
"""}, [{"name": name}, {"name": "RUN"}])
    assert [(packet["name"], packet["command"], packet["fields"][0]["name"])
            for packet in packets] == ([
        (name, "RUN", "value"), ("write", name, "value"), ("read", "RUN", name),
    ] if valid else [])


def test_dispatch_description_prevents_explicit_admission(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "probe-dispatch-3865.md"
    source = (fixture.read_text().replace("| Command | Opcode |", "| Command | Request Opcode |")
              .replace("1 byte | none | Reserved", "1 | none | Reserved"))
    l3, l10, l12 = _docs(tmp_path, source)
    assert "reserved_opcodes" not in l3
    assert all(row.get("hex") != "0xFE" for row in l3["opcodes"])
    assert all(row.get("opcode_hex") != "0xFE" for row in l10["test_cases"])
    assert all("0xFE" not in str(row) for row in l12["behavioral_sequences"])


def test_unbound_return_block_stays_as_source_text(tmp_path):
    text = """### Line block read-back

READ_LINE (opcode 0x0C) returns the latched dot line as one block.

| Field | Bytes |
|---|---|
| header | 3 |
| payload | 768 |
| crc16 | 2 |

Total block size is 773 bytes. Payload words are sent least significant byte first.
"""
    l3, _, _ = _docs(tmp_path, text)
    assert not l3["opcodes"]
    assert "packet_formats" not in l3


@pytest.mark.parametrize("text", [
    "| Command | Request Opcode | Applies when |\n|---|---|---|\n| DEBUG | 0xFE | factory only |",
    COMMANDS + "| DEBUG | 0xFE | 2 or 4 bytes | No reply | |",
    "\n" + "\n".join("    " + row for row in
                     (COMMANDS + "| DEBUG | 0xFE | 1 | No reply | |").strip().splitlines()[2:]),
])
def test_unqualified_visible_dispatch_requires_valid_typed_cells(text):
    assert producer._declared_wire_commands({"spec.md": text}) == ({}, {}, {})


def test_packet_with_unknown_header_stays_source_text():
    text = """| Packet | Command | Direction | Field | Byte Offset | Remarks |
|---|---|---|---|---|---|
| line | READ | response | header | 0 | only in test mode |
"""
    assert not producer._declared_packet_formats({"spec.md": text}, [{"name": "READ"}])


def test_command_description_does_not_authorize_dispatch(tmp_path):
    text = """| Command | Request Opcode | Request Length | Response Opcode | Status | Description |
| --- | --- | --- | --- | --- | --- |
| READ_STATUS | 0x21 | 2 | 0xA4 | active | Status includes reserved bits. |
| DEBUG_MODE | 0xFE | 1 | 0xEF | | Diagnostic entry. Do not implement this command. |
| FACTORY_MODE | 0xFD | 1 | 0xED | prohibited | Diagnostic entry. |
"""
    l3, l10, l12 = _docs(tmp_path, text)
    assert [op["hex"] for op in l3["opcodes"]] == ["0x21"]
    assert "reserved_opcodes" not in l3
    assert all(case.get("opcode_hex") != "0xFE" for case in l10["test_cases"])
    assert all("debug_mode" not in sequence["name"] for sequence in l12["behavioral_sequences"])


def test_declared_request_lengths_and_packet_offsets_have_no_digit_cap(tmp_path):
    text = COMMANDS + """| READ | 0x21 | 1000003 | | 0xA4 |
| ZERO_BYTES | 0x22 | 0 bytes | | |

| Packet | Command | Direction | Field | Byte Range |
| --- | --- | --- | --- | --- |
| read_request | READ | request | tail | 1000000–1000001 |
"""
    l3, _, _ = _docs(tmp_path, text)
    request, = l3["opcodes"]
    assert request["hex"] == "0x21"
    assert request["rx_len"] == 1000003
    field, = l3["packet_formats"][0]["fields"]
    assert (field["byte_offset"], field["bytes"]) == (1000000, 2)


def test_large_declared_reply_length_does_not_create_unsourced_payload(tmp_path):
    text = """Command table
01 1 0 21 READ_WORD

| Command | Request Opcode | Reply Length | Response Opcode |
| --- | --- | --- | --- |
| READ_WORD | 0x21 | 1000000 bytes | 0xA4 |
"""
    l3, _, _ = _docs(tmp_path, text)
    reply, = l3["opcodes"]
    assert reply["tx_len"] == 1000000
    assert reply["response_opcode_hex"] == "0xA4"
    assert reply["response_payload_template"] == []


@pytest.mark.parametrize("prefix, suffix", [
    ("````md\n```\n", "\n````"),
    ("<pre>\n", "\n</pre>"),
])
def test_nested_or_raw_blocks_do_not_expose_command_tables(prefix, suffix):
    text = prefix + COMMANDS + "| READ_DATA | 0x21 | 2 | | 0xA4 |" + suffix
    assert producer._declared_wire_commands({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize("length", ["0", "002", "2 bytes", "1 byte", "+2", "9" * 5000])
def test_command_lengths_use_canonical_positive_decimals(length):
    text = COMMANDS + f"| READ_DATA | 0x21 | {length} | | 0xA4 |"
    claims, _, _ = producer._declared_wire_commands({"spec.md": text})
    assert not claims


def test_packet_span_cannot_exceed_declared_request_length(tmp_path):
    text = COMMANDS + """| READ_DATA | 0x21 | 2 | | 0xA4 |

| Packet | Command | Direction | Field | Byte Range |
| --- | --- | --- | --- | --- |
| host | READ_DATA | request | data | 0-2 |
"""
    l3, _, _ = _docs(tmp_path, text)
    packet, = l3["packet_formats"]
    assert packet["fields"] == []
    assert packet["source_conflicts"][0]["bytes"] == 3
    assert l3["opcodes"][0]["rx_len"] == 2
    assert packet["source_conflicts"][0]["evidence"]["line"] == 9
    assert packet["request_length_declaration"] == {
        "rx_len": 2, "evidence": "input/docs/spec.md:line 5",
    }


@pytest.mark.parametrize("other", ["nonsense", "0x42", "0x21", ""])
def test_competing_request_opcode_columns_cannot_dispatch(tmp_path, other):
    text = f"""| Command | Request Opcode | Opcode | Request Length |
| --- | --- | --- | --- |
| READ_DATA | 0x21 | {other} | 2 |
"""
    l3, l10, _ = _docs(tmp_path, text)
    assert not l3["opcodes"]
    assert not l10["test_cases"]
    assert set(l3["opcode_conflicts"]) == ({"0x21", "0x42"} if other == "0x42" else {"0x21"})
    row, = l3["opcode_conflicts"]["0x21"]["declarations"]
    assert row["evidence"] == "input/docs/spec.md:line 3"
    assert row["competing_opcode_cells"] == [["request opcode", "0x21"], ["opcode", other]]


@pytest.mark.parametrize("reply", ["do not use 0xB1", "response opcode 0xB1", "Forbidden"])
def test_free_text_does_not_supply_a_response_or_reservation(tmp_path, reply):
    text = f"""| Command | Request Opcode | Request Length | Reply |
| --- | --- | --- | --- |
| READ_DATA | 0x21 | 2 | {reply} |
"""
    l3, _, _ = _docs(tmp_path, text)
    assert not l3["opcodes"]
    assert "reserved_opcodes" not in l3


def test_same_command_name_cannot_dispatch_two_request_opcodes(tmp_path):
    docs = {
        "spec.md": COMMANDS + "| READ_DATA | 0x21 | 2 | | 0xA4 |",
        "second.md": COMMANDS + "| READ_DATA | 0x22 | 2 | | 0xA5 |",
    }
    l3 = json.loads(producer.gen_l3_cmd_protocol(tmp_path, docs, {}).path.read_text())
    assert not l3["opcodes"]
    assert set(l3["opcode_conflicts"]) == {"0x21", "0x22"}
    for conflict in l3["opcode_conflicts"].values():
        assert len(conflict["declarations"]) == 2


def test_repeated_command_row_reports_both_source_lines(tmp_path):
    row = "| READ_DATA | 0x21 | 2 | | 0xA4 |"
    l3, l10, _ = _docs(tmp_path, COMMANDS + row + "\n" + row)
    assert not l3["opcodes"]
    assert not l10["test_cases"]
    assert [claim["evidence"] for claim in l3["opcode_conflicts"]["0x21"]["declarations"]] == [
        "input/docs/spec.md:line 5", "input/docs/spec.md:line 6",
    ]


@pytest.mark.parametrize("reply", ["3 bytes", "No reply", "Reserved"])
def test_k1_reply_column_does_not_supply_a_contract(reply):
    text = ("| Command | Request Opcode | Request Length | Reply |\n"
            "|---|---|---|---|\n"
            f"| FETCH_DATA | 0x21 | 2 | {reply} |\n")
    assert producer._declared_wire_commands({"spec.md": text}) == ({}, {}, {})


@pytest.mark.parametrize("description", ["Do not implement this command.", "Returns data."])
def test_k1_description_is_carried_verbatim(description):
    text = ("| Command | Request Opcode | Status | Description |\n"
            "|---|---|---|---|\n"
            f"| FETCH_DATA | 0x21 | active | {description} |\n")
    claims, exclusions, conflicts = producer._declared_wire_commands({"spec.md": text})
    assert not exclusions and not conflicts
    assert claims["0x21"][0]["source_description"] == description


@pytest.mark.parametrize(("header", "value"), [("Request", "3"), ("Command Name", "ALIAS")])
def test_k2_unknown_headers_leave_table_as_text(header, value):
    text = ("| Command | Request Opcode | Request Length | " + header + " |\n"
            "|---|---|---|---|\n"
            f"| FETCH_DATA | 0x21 | 2 | {value} |\n")
    assert producer._declared_wire_commands({"spec.md": text}) == ({}, {}, {})


def test_k2_duplicate_length_keeps_both_cells():
    text = ("| Command | Request Opcode | Request Length | Request Length |\n"
            "|---|---|---|---|\n"
            "| FETCH_DATA | 0x21 | 2 | 2 |\n")
    claims, exclusions, conflicts = producer._declared_wire_commands({"spec.md": text})
    assert not claims and not exclusions
    row, = conflicts["0x21"]["declarations"]
    assert row["competing_cells"]["request length"] == [
        ("request length", "2"), ("request length", "2"),
    ]
