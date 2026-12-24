"""Counts and width modifiers are not concrete worked-example data operands."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spec_worked_example_extract as extract

def worded_pairs(text):
    return [(i["example_input"], i["example_output"]) for i in extract.extract(text)
            if i["kind"] == "worked_example"]

@pytest.mark.parametrize("text", [
    "The input interface accepts 5 input samples and the output returns a 5-bit word.",
    "Input is 12 bits and output is 6 bits.",
    "The input is sampled for 7 clock cycles, and the output remains active for 2 cycles.",
    "The input accepts 16 bytes and the output has 12 bits.",
])
def test_quantities_are_not_worked_example_values(text):
    assert worded_pairs(text) == []

@pytest.mark.parametrize(("text","left","right"), [
    ("For input 4-bit value 3, the output is 8-bit value 9.", "3", "9"),
    ("For input 3, the output is 9.", "3", "9"),
    ("Input 0 produces output 0.", "0", "0"),
    ("For input 16'h0002 the output is 32'h4.", "16'h0002", "32'h4"),
    ("Input 0x05 yields output 0x0A.", "0x05", "0x0A"),
])
def test_real_numeric_examples_remain(text,left,right):
    assert worded_pairs(text) == [([left],[right])]
