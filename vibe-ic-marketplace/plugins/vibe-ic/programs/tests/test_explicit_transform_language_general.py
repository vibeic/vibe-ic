"""General action phrasing: preserve context requirements, not benchmark-specific cases."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from task_nature_route import classify_task_nature
import pytest

PARTIAL = "\n```verilog\nmodule widget(input a, output y);\n// add missing logic\nendmodule\n```"
@pytest.mark.parametrize("prompt", [
    "Complete the given `widget` Verilog module.",
    "Complete the partially written module.",
    "Complete the provided design using SystemVerilog.",
    "Finish the provided `adapter` SystemVerilog RTL.",
    "Complete the given parameterized **`widget`** module.",
])
def test_partial_named_or_described_artifact(prompt):
    result=classify_task_nature(prompt+PARTIAL, False)
    assert result["nature"]=="completion"
    assert result["entry_nature"]=="completion"

@pytest.mark.parametrize("prompt", [
    "Complete the given `widget` Verilog module.",
    "Complete the partially written module.",
    "Complete the provided design using SystemVerilog.",
])
def test_missing_artifact_stays_generation(prompt):
    result=classify_task_nature(prompt, False)
    assert result["nature"]=="spec_generation"
    assert result["needs_ai_parse"] is True

@pytest.mark.parametrize("prompt", [
    "Perform an area optimization while maintaining equivalence.",
    "Conduct a timing optimisation on this implementation.",
    "Perform an **area optimization** while retaining behavior.",
])
def test_optimization_noun(prompt):
    assert classify_task_nature(prompt,True)["nature"]=="optimization"

@pytest.mark.parametrize("prompt", [
    "Perform a lint code review, addressing multiple drivers and width mismatches.",
    "Perform a **LINT code review** on the `widget` module, addressing the following issues.",
    "Conduct a lint review to fix multiple assigned outputs.",
])
def test_lint_defect_repair(prompt):
    assert classify_task_nature(prompt,True)["nature"]=="debug"

def test_review_without_repair_request_stays_unpinned():
    assert classify_task_nature("Perform a lint code review and report the observations.",True)["nature"]=="transform_existing_rtl"

def test_new_code_request_unchanged():
    assert classify_task_nature("Generate a complete code block for a new module.",False)["nature"]=="spec_generation"
