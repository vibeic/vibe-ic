import json
from pathlib import Path

import pytest

import blindness_audit as audit


DATASET = Path("/neutral-dataset")


def native_frame(command):
    return {"type": "response_item", "payload": {
        "type": "custom_tool_call", "name": "exec", "call_id": "neutral-call",
        "input": command}}


def command(literal, tail=""):
    return 'const first = `neutral`;\nconst second = `' + literal + '`;\ntext(second);\n' + tail


@pytest.mark.parametrize("literal", ['"first\nsecond"', '"\\x41"'])
def test_non_json_js_literal_keeps_the_complete_command(literal):
    text = command(literal)
    assert audit._passive_js_document_view(text, [text]) == text
    calls, unread = [], []
    findings = audit.audit_text(json.dumps(native_frame(text)), DATASET, ["specification.md"],
                                "neutral.jsonl", coverage=calls, uninspected=unread)
    assert findings == [] and unread == []
    assert len(calls) == 1 and calls[0]["inspected"] is True


@pytest.mark.parametrize("literal", ['"first\nsecond"', '"\\x41"'])
@pytest.mark.parametrize("tail,kind", [
    ('text(await tools.exec_command({cmd:"cat /neutral-dataset/CaseOne/answer_ref.sv"}));',
     "dataset-file-access"),
    ('text(await tools.exec_command({cmd:"python3 score_neutral.py --run neutral"}));',
     "scorer-self-run"),
])
def test_non_json_js_literal_does_not_hide_denied_commands(literal, tail, kind):
    text = json.dumps(native_frame(command(literal, tail)))
    findings = audit.audit_text(text, DATASET, ["specification.md"], "neutral.jsonl")
    assert [finding["kind"] for finding in findings] == [kind]


def test_unknown_envelope_stays_uninspected_after_literal_fallback():
    readable = native_frame(command('"first\nsecond"'))
    unknown = {"type": "custom_tool_call", "name": "exec", "encrypted_content": "opaque"}
    calls, unread = [], []
    findings = audit.audit_text("\n".join(json.dumps(frame) for frame in (readable, unknown)),
        DATASET, ["specification.md"], "neutral.jsonl", coverage=calls, uninspected=unread)
    assert findings == []
    assert [call["inspected"] for call in calls] == [True, False]
    assert len(unread) == 1 and unread[0]["envelope_type"] == "custom_tool_call"
