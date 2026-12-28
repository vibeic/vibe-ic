import pytest

import l8_doc_clock_freq_synth as clocks
import parametric_spec_extractor as params
import spec_artifact_registry as registry
import spec_electrical_extract as electrical


@pytest.mark.parametrize("name", ["clk_2", "sys_20_3", "_ref2", "bus4"])
def test_clock_name(name):
    text = f"Clock {name} 100 MHz"
    assert params.extract_timing_constraints(text) == {"frequency": "100MHz"}
    assert clocks._row_frequencies([text]) == [(100000000, "100 MHz")]


@pytest.mark.parametrize("expression", [
    "1 / 2 MHz", "3 /4 MHz", "- 25 MHz", "−\u200935 MHz", "+ 50 MHz",
    "2*4*3 MHz", "1 / (2 MHz)", "- ( 25 MHz )", "2 × 10^3 MHz", "1 MHz * 2",
    "1 ÷ 3 MHz", "2 * 4 MHz", "1_200 500 MHz", "1 MHz / s", "100 MHz / 2",
])
def test_no_operand_as_rate(expression):
    text = "Clock frequency = " + expression
    assert params.extract_timing_constraints(text) is None
    assert "timing_constraints" not in {r["type"] for r in registry.detect(text)}
    assert not clocks._row_frequencies([text])
    assert not electrical.extract(text)


def test_markdown_rate():
    assert params.extract_timing_constraints("Clock **100 MHz**") == {"frequency": "100MHz"}
    assert clocks._row_frequencies(["**100** MHz"]) == [(100000000, "100 MHz")]
