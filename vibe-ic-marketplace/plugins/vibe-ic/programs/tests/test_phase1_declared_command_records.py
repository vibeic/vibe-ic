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
    command, = result["declared_command_requests"]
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
    assert not result.get("declared_command_requests")
    assert not result["opcodes"]
    assert not result.get("command_source_conflicts")


@pytest.mark.parametrize("second", ["FETCH_DATA | 0x9A | 3", "FETCH_DATA | 0x9B | 4"])
def test_duplicate_command_identity_keeps_both_sources(tmp_path, second):
    header = "Command | Request Opcode | Request Length"
    docs = {"one.md": _table(header, "FETCH_DATA | 0x9A | 3"),
            "two.md": _table(header, second)}
    result = _l3(tmp_path, docs)
    assert not result.get("declared_command_requests")
    assert not result["opcodes"]
    claim = result["command_source_conflicts"]["0x9A"]
    assert {row["evidence"] for row in claim} == {
        "input/docs/one.md:line 3", "input/docs/two.md:line 3",
    }


def test_valid_competing_opcode_cells_are_unresolved(tmp_path):
    table = _table("Command | Request Opcode | Opcode | Request Length",
                   "FETCH_DATA | 0x9A | 0x9A | 3")
    result = _l3(tmp_path, {"spec.md": table})
    assert not result.get("declared_command_requests")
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
    assert l3["declared_command_requests"][0]["rx_len"] == 3
    assert not l3["opcodes"]
    assert l10["known_answer_vector_census"]["transport"]["kind"] == "undeclared"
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
    assert result["declared_command_requests"][0]["rx_len"] == 3
    assert result["payload_semantics"] is None
    assert result["no_payload_semantics_in_input"] is True
    assert result["crc_parameters"] is None


@pytest.mark.parametrize("bound", [
    "Request length must not exceed 0x01 bytes.",
    "The Request length must not exceed 0x01 bytes.",
    "Request length maximum 0x01 bytes.",
    "Request length <= 0x01 bytes.",
])
def test_declared_request_length_cannot_exceed_explicit_ceiling(tmp_path, bound):
    text = "## Command Table\n0x21 TAKE_SAMPLE\n\n"
    text += _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text += f"\n\n{bound}"
    l3 = _l3(tmp_path, {"command_protocol.md": text})
    claim, = l3["opcodes"]
    assert l3["len_max"] == "0x01"
    assert claim["rx_len"] == "var"
    table, ceiling = l3["command_source_conflicts"]["0x21"]
    assert table["rx_len"] == 2
    assert ceiling["maximum_rx_len"] == 1
    assert {table["evidence"], ceiling["evidence"]} == {
        "input/docs/command_protocol.md:line 6", "input/docs/command_protocol.md:line 8",
    }


def test_declared_request_opcode_fits_explicit_width(tmp_path):
    text = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text += "\n\nAll request opcodes are 4 bits wide."
    l3 = _l3(tmp_path, {"command_protocol.md": text})
    assert not l3["opcodes"]
    assert "0x21" in l3["command_source_conflicts"]


@pytest.mark.parametrize("block", [
    "```text\nAll request opcodes are 4 bits wide.\n```",
    "<pre>\nRequest length must not exceed 0x01 bytes.\n</pre>",
])
def test_non_specification_block_cannot_limit_command_request(tmp_path, block):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    l3 = _l3(tmp_path, {"spec.md": f"{table}\n\n{block}"})
    command, = l3["declared_command_requests"]
    assert command["rx_len"] == 2
    assert not l3.get("command_source_conflicts")


@pytest.mark.parametrize("invalid_row", [False, True])
def test_command_notes_cannot_supply_a_limit_during_disk_replay(tmp_path, invalid_row):
    bound = "Request length must not exceed 0x01 bytes."
    rows = ["TAKE_SAMPLE | 0x21 | 2 | " + ("Routine sampling." if invalid_row else bound)]
    if invalid_row:
        rows.append("ANY | 0x21 | 02 | " + bound)
    legacy = "## Command Table\n0x21 TAKE_SAMPLE\n\n"
    text = legacy + _table("Command | Request Opcode | Request Length | Notes", *rows)
    normalized = tmp_path / "phase1" / "input_doc" / "command_protocol.txt"
    normalized.parent.mkdir(parents=True)
    normalized.write_text(text)
    l3 = _l3(tmp_path, {"command_protocol.md": text})
    assert l3["len_max"] is None
    assert l3["opcodes"][0]["rx_len"] == 2
    l10 = json.loads(producer.gen_l10_test_cases(tmp_path, {"command_protocol.md": text}, l3).path.read_text())
    assert "send_take_sample_len_at_max" not in json.dumps(l10)
    assert "send_take_sample_len_above_max" not in json.dumps(l10)


def test_placeholder_is_not_a_competing_command_name(tmp_path):
    text = "## Command Table\n2 4 0 21 [21,A5] [22,33,44,55]\n\n"
    text += _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    l3 = _l3(tmp_path, {"command_protocol.md": text})
    claim, = l3["opcodes"]
    assert claim["name"] == "TAKE_SAMPLE"
    assert claim["rx_len"] == 2
    assert not l3.get("command_source_conflicts")


@pytest.mark.parametrize("subheading", ["", "### Parts\n\n"])
def test_historical_command_table_does_not_declare_current_request(tmp_path, subheading):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    spec = "## Historical design example\n\n" + subheading + table
    assert not _l3(tmp_path, {"spec.md": spec}).get("declared_command_requests")


@pytest.mark.parametrize("subheading", ["", "### Parts\n\n"])
def test_historical_opcode_width_does_not_limit_current_request(tmp_path, subheading):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    history = "\n\n## Historical design example\n\n" + subheading + "All request opcodes are 4 bits wide."
    result = _l3(tmp_path, {"spec.md": table + history})
    command, = result["declared_command_requests"]
    assert command["hex"] == "0x21"
    assert not result.get("command_source_conflicts")


def test_setext_history_keeps_command_rows_and_bounds_in_source_text(tmp_path):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    historical = _table("Command | Request Opcode | Request Length", "PAST | 0x23 | 3")
    text = (table + "\n\nHistorical interface example\n----------------------------\n\n"
            + historical + "\n\nAll request opcodes are 4 bits wide.")
    l3 = _l3(tmp_path, {"spec.md": text})
    assert [claim["name"] for claim in l3["declared_command_requests"]] == ["TAKE_SAMPLE"]
    assert not l3.get("command_source_conflicts")


@pytest.mark.parametrize("heading", [
    "Historical command examples for the\nprevious layout\n=============================",
    "Historical interface | archived\n-----------------------------",
])
def test_setext_history_title_cannot_declare_request(tmp_path, heading):
    table = _table("Command | Request Opcode | Request Length", "PAST | 0x23 | 3")
    text = f"{heading}\n\n{table}"
    assert not _l3(tmp_path, {"spec.md": text}).get("declared_command_requests")


def test_thematic_break_after_table_does_not_make_its_cells_a_heading(tmp_path):
    historical_word = _table("Signal | Description", "READY | Historical name only")
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = f"{historical_word}\n---\n\n{table}"
    command, = _l3(tmp_path, {"spec.md": text})["declared_command_requests"]
    assert command["name"] == "TAKE_SAMPLE"


def test_fenced_heading_cannot_hide_current_request(tmp_path):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = f"~~~md\n## Historical design example\n~~~\n\n{table}"
    command, = _l3(tmp_path, {"spec.md": text})["declared_command_requests"]
    assert command["name"] == "TAKE_SAMPLE"


@pytest.mark.parametrize("other", [
    "```text\nRequest length must not exceed 0x01 bytes.\n```",
    "<pre>\nRequest length must not exceed 0x01 bytes.\n</pre>",
    "## Historical example\n\nRequest length must not exceed 0x01 bytes.",
    "Response length must not exceed 0x01 bytes.",
    _table("Command | Request Opcode | Request Length | Unknown",
           "OTHER | 0x44 | 2 | Request length must not exceed 0x01 bytes."),
    _table("Command | Request Opcode | Request Length",
           "OTHER | 0x44 | 2 | Request length must not exceed 0x01 bytes."),
])
def test_legacy_maximum_is_not_typed_request_authority(tmp_path, other):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"command_protocol.md": f"## Command Table\n0x21 TAKE_SAMPLE\n\n{table}\n\n{other}"})
    assert result["len_max"] == "0x01"
    assert not result.get("command_source_conflicts")
    assert result["opcodes"][0]["rx_len"] == 2


def test_explicit_hex_ceiling_uses_the_whole_literal(tmp_path):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 16777217")
    result = _l3(tmp_path, {"command_protocol.md":
        f"## Command Table\n0x21 TAKE_SAMPLE\n\n{table}\n\nRequest length must not exceed 0x0100000000 bytes."})
    assert not result.get("command_source_conflicts")
    assert result["opcodes"][0]["rx_len"] == 16777217


@pytest.mark.parametrize(("bound", "field", "value"), [
    ("Request length must be at least 3 bytes.", "minimum_rx_len", 3),
    ("Request length must not\nexceed 1 byte.", "maximum_rx_len", 1),
])
@pytest.mark.parametrize("separate", [False, True])
def test_request_length_reconciles_current_prose_bounds(tmp_path, bound, field, value, separate):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    docs = {"command_protocol.md": table}
    if separate:
        docs["limits.md"] = bound
    else:
        docs["command_protocol.md"] += "\n\n" + bound
    result = _l3(tmp_path, docs)
    request, limit = result["command_source_conflicts"]["0x21"]
    assert request["rx_len"] == 2
    assert limit[field] == value
    assert limit["quote"] == bound


@pytest.mark.parametrize(("prose_opcode", "bound", "expected"), [
    ("0x22", "", {"0x21", "0x31", "0x22"}),
    ("0x21", "All request opcodes are 4 bits wide.", {"0x21", "0x31"}),
])
def test_duplicate_requests_keep_other_conflicting_source_evidence(tmp_path, prose_opcode, bound, expected):
    table = _table("Command | Request Opcode | Request Length",
                   "TAKE_SAMPLE | 0x21 | 2", "TAKE_SAMPLE | 0x31 | 4")
    result = _l3(tmp_path, {"command_protocol.md":
        f"## Command Table\n{prose_opcode} TAKE_SAMPLE\n\n{table}\n\n{bound}"})
    claims = result["command_source_conflicts"]["0x21"]
    assert {claim["hex"] for claim in claims if "hex" in claim} == expected
    if bound:
        assert [claim["opcode_width_bits"] for claim in claims if "opcode_width_bits" in claim] == [4]


@pytest.mark.parametrize("paragraph", [
    "It is false that\nRequest length must not exceed 0x01 bytes.",
    "Request length must not exceed 0x01 bytes\nonly in the obsolete mode.",
    "> Historical example:\nRequest length must not exceed 0x01 bytes.",
    "- Historical example:\n  Request length must not exceed 0x01 bytes.",
    "- Historical example:\n\n  Request length must not exceed 0x01 bytes.",
    "Request length must not exceed 0x01 bytes.\n    only in the obsolete mode.",
])
def test_request_bound_requires_a_current_standalone_paragraph(tmp_path, paragraph):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = f"## Command Table\n0x21 TAKE_SAMPLE\n\n{table}\n\n{paragraph}"
    result = _l3(tmp_path, {"command_protocol.md": text})
    assert not result.get("command_source_conflicts")
    assert result["opcodes"][0]["rx_len"] == 2


@pytest.mark.parametrize(("bound", "role", "value"), [
    ("Request length must be at most 1 byte.", "maximum_rx_len", 1),
    ("Request length must be between 3 and 8 bytes.", "minimum_rx_len", 3),
    ("Request frame length must be between 0 and 1 byte.", "maximum_rx_len", 1),
])
def test_request_length_compares_each_explicit_bound(tmp_path, bound, role, value):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"command_protocol.md": f"{table}\n\n{bound}"})
    request, limit = result["command_source_conflicts"]["0x21"]
    assert request["rx_len"] == 2
    assert limit[role] == value


@pytest.mark.parametrize("heading", [
    "## Prohibited Commands",
    "## Reserved Commands",
    "## Commands: reserved",
    "## Reserved Commands:",
    "## Command Table\n\nThe following commands are reserved for future use.",
    "## **Reserved Commands**",
    "## Commands reserved for future use",
    "Reserved commands\n=================",
    "## Command Table\n\nThe following commands are reserved and must never execute.",
])
def test_reserved_command_scope_cannot_declare_active_requests(tmp_path, heading):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"command_protocol.md": f"{heading}\n\n{table}"})
    assert not result.get("declared_command_requests")
    assert not result.get("command_source_conflicts")
    assert not result["opcodes"]


@pytest.mark.parametrize(("indent", "active"), [("  ", False), ("", True)])
def test_command_table_after_list_blank_respects_indentation(tmp_path, indent, active):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = "- Historical example:\n\n" + "\n".join(indent + line for line in table.splitlines())
    result = _l3(tmp_path, {"spec.md": text})
    assert bool(result.get("declared_command_requests")) is active


def test_current_command_heading_ends_a_reserved_table_leadin(tmp_path):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = f"The following commands are reserved.\n\n## Current Commands\n\n{table}"
    result = _l3(tmp_path, {"command_protocol.md": text})
    assert result["declared_command_requests"][0]["rx_len"] == 2


@pytest.mark.parametrize("heading", ["Prohibited Commands", "Commands: reserved"])
def test_prohibited_command_section_cannot_limit_current_requests(tmp_path, heading):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    text = f"{table}\n\n## {heading}\n\nRequest length must be at most 1 byte."
    result = _l3(tmp_path, {"command_protocol.md": text})
    assert not result.get("command_source_conflicts")
    assert result["declared_command_requests"][0]["rx_len"] == 2


def test_setext_heading_can_resume_current_command_scope(tmp_path):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"command_protocol.md":
        f"## Historical examples\n\nCurrent protocol\n================\n\n{table}"})
    assert result["declared_command_requests"][0]["rx_len"] == 2


@pytest.mark.parametrize("bound", [
    "Request length must not exceed 0x01 bytes.",
    "All request opcodes are 4 bits wide.",
])
def test_short_table_row_cannot_supply_a_prose_bound(tmp_path, bound):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"spec.md": f"{table}\n{bound}"})
    assert not result.get("command_source_conflicts")
    assert result["declared_command_requests"][0]["rx_len"] == 2


@pytest.mark.parametrize(("paragraph", "expected"), [
    ("Request length must not exceed\n    1 byte.", {"maximum_rx_len": 1}),
    ("Request length must not exceed 0x01 bytes.\nRequest length must be at least 3 bytes.",
     {"maximum_rx_len": 1, "minimum_rx_len": 3}),
    ("Request length must not exceed 0x01 bytes. Request length must be at least 3 bytes.",
     {"maximum_rx_len": 1, "minimum_rx_len": 3}),
])
def test_complete_request_bound_paragraph_retains_all_claims(tmp_path, paragraph, expected):
    table = _table("Command | Request Opcode | Request Length", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"spec.md": f"{table}\n\n{paragraph}"})
    claims = result["command_source_conflicts"]["0x21"]
    assert {key: claim[key] for claim in claims for key in expected if key in claim} == expected


def test_duplicate_request_conflict_includes_equal_legacy_source(tmp_path):
    table = _table("Command | Request Opcode | Request Length",
                   "TAKE_SAMPLE | 0x21 | 2", "TAKE_SAMPLE | 0x21 | 2")
    result = _l3(tmp_path, {"command_protocol.md":
        f"## Command Table\n\n2 4 0 21 [21,A5] [22,33,44,55] TAKE_SAMPLE\n\n{table}"})
    claims = result["command_source_conflicts"]["0x21"]
    assert len(claims) == 3
    assert all(claim["rx_len"] == 2 for claim in claims)
