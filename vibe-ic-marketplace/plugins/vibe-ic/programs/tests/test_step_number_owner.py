"""flow/steps.json owns the step number; the other step tables follow it.

The runner prints "step N" from the row's 1-based position in flow/steps.json.
flow/flow109.json (phases, stages, tool descriptions) lists the same rows in the
same order and carries no position of its own; its D-ids and the step ids of
flow/phase1_phase2_phase3.yaml are legacy aliases the steps.json rows record.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STEPS = json.loads((ROOT / "flow/steps.json").read_text())["steps"]
REGISTRY = json.loads((ROOT / "flow/flow109.json").read_text())


def slug(title):
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")


def test_the_runner_numbers_from_steps_json():
    assert flow_engine.TABLE == ROOT / "flow/steps.json"


def test_flow109_rows_follow_steps_json_order_and_carry_no_position():
    assert [slug(row["name"]) for row in REGISTRY["rows"]] == [row["name"] for row in STEPS]
    assert not [row["id"] for row in REGISTRY["rows"] if "position" in row]


def test_flow109_ids_are_the_aliases_steps_json_records():
    assert [row["id"] for row in REGISTRY["rows"]] == [row["legacy_id"]["registry"] for row in STEPS]


def test_tool_descriptions_name_the_role_not_a_model():
    tools = [profile.get("tools", "") for row in REGISTRY["rows"] for profile in row["profiles"]]
    assert not [text for text in tools if re.search(r"\b(Codex|Claude|GPT|Fable|Opus)\b", text)]
