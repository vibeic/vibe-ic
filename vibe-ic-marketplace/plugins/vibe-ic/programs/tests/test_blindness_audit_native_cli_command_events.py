"""Read the command in native CLI events, without scanning tool output."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import blindness_audit as audit


@pytest.mark.parametrize("event", ["item.started", "item.completed"])
@pytest.mark.parametrize("command,expected", [
    ("cat /synthetic-input/unit/specification.md", []),
    ("cat /synthetic-input/unit/unit_ref.sv", ["dataset-file-access"]),
    ("python3 score_probe.py --run local", ["scorer-self-run"]),
])
def test_native_command_event_is_inspected(event, command, expected):
    frame = {"type": event, "item": {
        "type": "command_execution", "id": "item_2", "command": command,
        "aggregated_output": "cat /synthetic-input/unit/unit_ref.sv",
    }}
    coverage, uninspected = [], []
    findings = audit.audit_text(
        json.dumps(frame), Path("/synthetic-input"), ["specification.md"],
        "native.jsonl", coverage=coverage, uninspected=uninspected)
    assert [f["kind"] for f in findings] == expected
    assert len(coverage) == 1 and coverage[0]["inspected"]
    assert uninspected == []


@pytest.mark.parametrize("command", [None, "", {"encoded": "opaque"}])
def test_native_cli_with_no_readable_command_remains_unmeasured(tmp_path, command):
    transcript = tmp_path / "native.jsonl"
    transcript.write_text(json.dumps({"type": "item.completed", "item": {
        "type": "command_execution", "id": "item_3", "command": command,
        "aggregated_output": "echo output is not an executed command",
    }}) + "\n")
    result = subprocess.run([
        sys.executable, str(Path(audit.__file__)),
        "--dataset", "/synthetic-input", str(transcript),
    ], capture_output=True, text=True, timeout=20)
    assert result.returncode == audit.EXIT_AUDIT_ERROR, result.stdout + result.stderr
    assert "NOT MEASURED" in result.stderr
