"""Reset evidence preserves original line-wrapped qualification."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as sc

@pytest.mark.parametrize("text,mode,polarity",[
    ('A clocked storage element has an asynchronous\nreset "wipe".','asynchronous',None),
    ('Use an active-low\nasynchronous\nreset "flush".','asynchronous','active-low'),
    ('A synchronous\nreset signal "clear_req" is required.','synchronous',None),
    ('The register needs an active-high synchronous\nreset\n"initialize".','synchronous','active-high'),
])
def test_wrapped_reset_retains_qualifier_and_name(text,mode,polarity):
    expected=sc._detect_reset_mode_polarity(text)
    evidence=sc._reset_context(text)
    assert mode in evidence
    assert '"' in evidence
    if polarity:
        assert polarity in evidence
    assert sc._detect_reset_mode_polarity(evidence)[0]==mode

def test_checklist_evidence_is_self_contained():
    text='A positive edge register has an asynchronous\nreset "wipe".'
    reset=next(x for x in sc.extract_checklist(text) if x.kind=='reset')
    assert "asynchronous" in reset.requirement
    assert 'asynchronous reset "wipe"' in reset.evidence

@pytest.mark.parametrize("text",[
    'An asynchronous interface.\nReset initializes counters.',
    'Asynchronous bus traffic.\n\nReset initializes counters.',
    'Asynchronous\n\nReset initializes counters.',
    'An asynchronous interface;\nReset initializes counters.',
    'An asynchronous interface\n- Reset initializes counters.',
])
def test_unrelated_clause_does_not_leak_reset_mode(text):
    assert 'asynchronous' not in sc._reset_context(text)
