"""Bare binary in a literal opcode map is not a decimal code."""
from spec_enumset_extract import extract, as_checklist_items
from spec_coverage_check import attribute_coverage

MAP = """
The opcode selects the command:
- **Wait** (`opcode = 001`): hold value.
- **Fetch** (`opcode = 010`): fetch value.
- **Store** (`opcode = 011`): store value.
- **Clear** (`opcode = 100`): clear value.
"""

def members(text):
    return [x for x in extract(text) if x["kind"] == "enum_set"]

def test_bare_binary_maps_are_typed_without_altering_source_evidence():
    entries = members(MAP)
    assert [x["coverage_tokens"][0] for x in entries] == ["3'b001", "3'b010", "3'b011", "3'b100"]
    assert "opcode = 010" in entries[1]["evidence"]
    assert "010 ->" in entries[1]["requirement"]

def test_hdl_stimulus_and_wrong_decimal_are_distinguished():
    items = [x for x in as_checklist_items(MAP) if x.kind == "enum_set"]
    target = next(x for x in items if "010 ->" in x.requirement)
    attribute_coverage([target], "initial begin op = 3'b010; #1; if(y!==8'h35) $fatal; end", [])
    assert target.covered
    attribute_coverage([target], "initial begin op = 10; #1; if(y!==8'h35) $fatal; end", [])
    assert not target.covered

def test_decimal_table_does_not_become_binary():
    entries = members("| Code | Description |\n|---|---|\n|12|Fetch|\n|13|Store|\n|14|Clear|")
    assert [x["coverage_tokens"][0] for x in entries] == ["12","13","14"]
