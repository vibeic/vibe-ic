"""L10 does not invent reply / no-wake cases the design documents contradict.

PWM4 (benchmark-data ic/pwm4) declares a write-only command table:
"Payload format: ... There is no response payload." and has no wake protocol.
Phase 1 still emitted `send_<op>_happy` ("DUT replies per
response_payload_template") and `send_<op>_no_wake` ("DUT silent (no response
frame)") per opcode: 18 cases no testbench can ground, which kept Step 109
NOT_MEASURED. An explicit declaration removes them; silence keeps main's cases.
The REAL `gen_l3_cmd_protocol` + `gen_l10_test_cases` are the fixture.
"""
import json

import pytest

p1 = pytest.importorskip("phase1_doc_one_shot_runner")

PWM4_TABLE = """## SPI transactions

Each CS-low transaction contains exactly 24 rising SCLK edges. A write command
is `0x80 | address`; data is sent bit 15 first. Unmapped addresses have no effect.

Payload format: a 16-bit unsigned register value, high byte first, following the 8-bit command.{tail}

### Command table

| Opcode | Command | Payload | Description |
|---|---|---|---|
| 0x80 | WRITE_PERIOD0 | 16-bit unsigned value | Write channel 0 pending period. |
| 0x81 | WRITE_PERIOD1 | 16-bit unsigned value | Write channel 1 pending period. |
| 0x88 | WRITE_ENABLE | bits 3:0 channel enables | Write pending enables. |
"""
NO_RESPONSE = " There is no response payload."


def _l10(tmp_path, text, l2=None):
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True, exist_ok=True)
    docs = {"design_description.md": text}
    p1.gen_l3_cmd_protocol(tmp_path, docs, l2 or {})
    l3 = json.loads((tmp_path / "phase1" / "generated_docs"
                     / "L3_CMD_PROTOCOL.json").read_text())
    assert [op["hex"] for op in l3["opcodes"]] == ["0x80", "0x81", "0x88"]
    p1.gen_l10_test_cases(tmp_path, docs, l3)
    return json.loads((tmp_path / "phase1" / "generated_docs"
                       / "L10_TEST_CASES.json").read_text())


def _kinds(doc):
    return sorted(c["kind"] for c in doc["test_cases"] if c.get("opcode_hex"))


def test_pwm4_declared_no_response_emits_no_reply_or_no_wake_case(tmp_path):
    doc = _l10(tmp_path, PWM4_TABLE.format(tail=NO_RESPONSE))
    names = [c["name"] for c in doc["test_cases"]]
    assert not [n for n in names if n.endswith(("_happy", "_no_wake"))], names
    assert not any("response_payload_template" in str(c.get("expected"))
                   for c in doc["test_cases"])
    dropped = doc["extraction_evidence"]["not_derived_from_L3"]
    assert {d["literal"] for d in dropped} == {
        f"send_write_{x}_{k}" for x in ("period0", "period1", "enable")
        for k in ("happy", "no_wake")}
    assert all("There is no response payload" in d["label"] for d in dropped)


def test_silent_documents_keep_mains_cases(tmp_path):
    doc = _l10(tmp_path, PWM4_TABLE.format(tail=""))
    assert _kinds(doc) == ["happy_path"] * 3 + ["pre_wake_false"] * 3
    assert "not_derived_from_L3" not in doc.get("extraction_evidence", {})


def test_a_conditional_no_response_is_not_a_protocol_declaration(tmp_path):
    text = PWM4_TABLE.format(
        tail=" An unmapped address gets no response frame from the DUT.")
    assert _kinds(_l10(tmp_path, text)) == ["happy_path"] * 3 + ["pre_wake_false"] * 3


def test_a_declared_response_keeps_the_reply_cases(tmp_path):
    text = PWM4_TABLE.format(
        tail=" Each command is answered by a response payload echoing the opcode.")
    assert _kinds(_l10(tmp_path, text)) == ["happy_path"] * 3 + ["pre_wake_false"] * 3


def test_a_declared_wake_protocol_keeps_the_no_wake_cases(tmp_path):
    text = PWM4_TABLE.format(
        tail=NO_RESPONSE + " A wake pulse is required before the first command.")
    doc = _l10(tmp_path, text)
    assert _kinds(doc) == ["pre_wake_false"] * 3


@pytest.mark.parametrize("sentence", [
    "There is no response payload.",
    "There are no reply frames.",
    "Response payload: none",
    "No response frames are returned.",
])
def test_declaration_forms(sentence):
    assert p1._l10_declared_no_response({}, {"d.md": sentence})


@pytest.mark.parametrize("sentence", [
    "",
    "The DUT gives no response to an unmapped address.",
    "If the CRC fails there is no reply.",
    "Response payload: 2 bytes, status first.",
])
def test_non_declarations(sentence):
    assert p1._l10_declared_no_response({}, {"d.md": sentence}) is None


# --- review rev-s109 (REJECT b47d22b5): the reviewer's own inputs -------------
REVIEW_TABLE = """## SPI transactions

A write command is `0x80 | address`; a read command is `0x00 | address`.
{a}

### Command table

| Opcode | Command | Payload | Description |
|---|---|---|---|
| 0x80 | WRITE_CTRL | 16-bit value | Write control register. |
| 0x00 | READ_STATUS | none | Read status register{row} |
"""
REVIEW_ROW = "; the DUT returns a 16-bit response payload."
MAIN_CASES = ["send_read_status_happy", "send_read_status_no_wake",
              "send_write_ctrl_happy", "send_write_ctrl_no_wake"]


def _review_l10(tmp_path, a, row=REVIEW_ROW):
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True, exist_ok=True)
    docs = {"design_description.md": REVIEW_TABLE.format(a=a, row=row)}
    p1.gen_l3_cmd_protocol(tmp_path, docs, {})
    l3 = json.loads((tmp_path / "phase1" / "generated_docs"
                     / "L3_CMD_PROTOCOL.json").read_text())
    p1.gen_l10_test_cases(tmp_path, docs, l3)
    doc = json.loads((tmp_path / "phase1" / "generated_docs"
                      / "L10_TEST_CASES.json").read_text())
    return sorted(c["name"] for c in doc["test_cases"])


@pytest.mark.parametrize("a", [
    "",
    "If the CRC check fails, there is no response frame.",
    "For write commands there is no response payload; read commands return "
    "a 16-bit response payload on MISO.",
    "On an invalid opcode there are no response bytes.",
])
def test_reviewer_inputs_equal_main(tmp_path, a):
    assert _review_l10(tmp_path, a) == MAIN_CASES


@pytest.mark.parametrize("a", [
    "If the CRC check fails, there is no response frame.",
    "On an invalid opcode there are no response bytes.",
    "When CS rises early there is no response payload.",
    "Unless enabled, there are no reply frames.",
])
def test_a_conditional_sentence_is_not_a_declaration_without_any_response_text(tmp_path, a):
    assert _review_l10(tmp_path, a, row=".") == MAIN_CASES


def test_an_unconditional_declaration_drops_both_opcodes(tmp_path):
    assert _review_l10(tmp_path, "There is no response payload.", row=".") == []


def test_a_declared_response_anywhere_keeps_every_case(tmp_path):
    assert _review_l10(tmp_path, "There is no response payload.") == MAIN_CASES


def test_an_opcode_with_documented_response_bytes_keeps_its_cases(tmp_path):
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True, exist_ok=True)
    doc = ("# CMD table\nThere is no response payload.\nRxLen\tTxLen\tTxAddr\tOpcode\n"
           "4\t2\t00\t20\t[0x20,0x00]\t[0x21,0x5A]\tLOAD word\n"
           "4\t1\t00\t30\tSTORE word\n")
    docs = {"cmd_protocol.md": doc}
    p1.gen_l3_cmd_protocol(tmp_path, docs, {"protocol_overview": {"half_duplex": True}})
    l3 = json.loads((tmp_path / "phase1" / "generated_docs"
                     / "L3_CMD_PROTOCOL.json").read_text())
    documented = {op["hex"] for op in l3["opcodes"]
                  if op.get("response_payload_template_extracted")}
    assert documented, l3["opcodes"]
    p1.gen_l10_test_cases(tmp_path, docs, l3)
    cases = json.loads((tmp_path / "phase1" / "generated_docs"
                        / "L10_TEST_CASES.json").read_text())["test_cases"]
    kept = {c["opcode_hex"] for c in cases if c.get("kind") == "happy_path"}
    assert kept == documented


# --- review rev-s109 r2 (REJECT 958f877d): a qualifier after the match, or a
# subject / colon prefix, is not a protocol declaration ------------------------
@pytest.mark.parametrize("a", [
    "There is no response frame if the CRC check fails.",
    "There are no response bytes when the address is unmapped.",
    "Write commands are posted: there is no response payload. "
    "Read commands shift out data on MISO.",
    "Writes are posted, i.e. there is no response payload.",
])
def test_a_qualified_sentence_keeps_mains_cases(tmp_path, a):
    assert _review_l10(tmp_path, a,
                       row="; the DUT shifts out the 16-bit status word on MISO.") == MAIN_CASES
    assert _review_l10(tmp_path, a, row=".") == MAIN_CASES
