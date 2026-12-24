"""Period/range quantities are not an input-to-output latency."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as cov

@pytest.mark.parametrize("text", [
    "Counter wraps with a period of 64 cycles.",
    "The state machine cycles through 12 clock cycles.",
    "The counter is counted from the 0-31 cycle.",
    "The register has a period: 5 cycles.",
])
def test_period_or_range_is_not_output_latency(text):
    assert cov._detect_latency(text) is None

@pytest.mark.parametrize(("text", "expected"), [
    ("Output latency is 4 cycles.", "4-cycle latency"),
    ("Outputs use a 6-cycle latency from input.", "6-cycle latency"),
    ("Counter wraps with a period of 64 cycles. Output latency is 4 cycles.", "4-cycle latency"),
    ("The register has a 3-cycle latency, and a period of 8 cycles.", "3-cycle latency"),
    ("The output is valid after 9 cycles.", "9-cycle latency"),
    ("Output latency ranges from 0-3 cycles.", "3-cycle latency"),
])
def test_explicit_or_possible_output_latency_is_not_discarded(text, expected):
    assert cov._detect_latency(text) == expected

@pytest.mark.parametrize(("text","expected"), [
    ("Controller uses 7 clock cycles of acquire, 3 clock cycles of release, and 5 clock cycles of idle.", None),
    ("Controller uses 7 cycles of acquire and 3 cycles of release. Output latency is 4 cycles.", "4-cycle latency"),
    ("Controller uses 3 cycles of setup, 4 cycles of latency.", "4-cycle latency"),
    ("Output timing table: Output latency is 4 clock cycles.", "4-cycle latency"),
])
def test_phase_duration_sequence_is_distinct_from_latency(text, expected):
    assert cov._detect_latency(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("The filter output is valid after a period of 4 clock cycles.", "4-cycle latency"),
    ("The filter output is valid after\na period of 4 clock cycles.", "4-cycle latency"),
    ("After a period of 4 clock cycles, the output is valid.", "4-cycle latency"),
    ("done is asserted after a period of 5 cycles.", "5-cycle latency"),
    ("Wait period: 6 cycles before output is valid.", "6-cycle latency"),
    ("The result appears after 2 cycles of setup and 3 cycles of compute.", "2-cycle latency"),
    ("Total latency is 2 cycles of setup and 3 cycles of compute.", "2-cycle latency"),
])
def test_period_that_delays_the_output_stays_a_latency(text, expected):
    assert cov._detect_latency(text) == expected
    assert expected in [i.evidence for i in cov.extract_checklist(text) if i.kind == "latency"]
