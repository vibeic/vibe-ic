"""Generic heading-boundary controls; no benchmark inputs or answers."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from spec_worked_example_extract import extract

def pairs(text):
    return [(x["example_input"],x["example_output"]) for x in extract(text) if x["kind"]=="worked_example"]

def test_inline_example_stops_before_unrelated_heading():
    assert pairs("""## Interface
- Example: If `sample = 3'd2` and `SIZE = 4`, the encoded word is 0100.
## Timing
The output updates at the rising edge.
### Illustrative Example
With `sample = 4'd5`, `SIZE = 8`, and an active clock:
The encoded word updates to 00100000.
""")==[]

def test_illustrative_example_with_explicit_labels():
    assert pairs("""### Illustrative Example
#### Inputs
- sample = 3
#### Outputs
- result = 9
""")==[(["sample = 3"],["result = 9"])]

def test_heading_preceded_by_blank_line_still_terminates():
    assert pairs("""Intro.

## Example
### Inputs
- source = 7
### Outputs
- sink = 14
## Later specification
- counter = 19
""")==[(["source = 7"],["sink = 14"])]

def test_plain_heading_keeps_explicit_nested_label_sections():
    assert pairs("""**Example 1**
### Inputs
- source = 2
### Outputs
- sink = 6
## Constraints
- capacity = 14
""")==[(["source = 2"],["sink = 6"])]

def test_separate_markdown_examples_never_cross_pair():
    assert pairs("""### Example One
Inputs:
- source = 2
### Illustrative Example Two
Outputs:
- sink = 6
""")==[]

def test_unrelated_examples_do_not_remove_real_nested_pair():
    assert pairs("""## Example of Usage
### Inputs
- operand = 4
### Outputs
- result = 16
## Implementation
- mode = 7
""")==[(["operand = 4"],["result = 16"])]
