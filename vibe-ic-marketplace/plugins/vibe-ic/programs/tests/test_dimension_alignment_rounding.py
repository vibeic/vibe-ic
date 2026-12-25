"""Neutral dimensional granules versus a real arithmetic rounding result."""
import subprocess
import sys
from pathlib import Path

import pytest
import spec_numeric_pack_extract as extract

SIZING = [
    "Parameter TABLE_DEPTH defines the depth of the storage array (rounded up to the next power of two).",
    "Defines the width of `bank_index`, which selects a storage bank (rounded up to a power of two).",
    "The buffer capacity parameter is rounded up to a multiple of 8 entries.",
    "The address width constant is rounded up to the next byte boundary.",
    "Parameter BLOCK_COUNT defines the capacity of the queue (rounded up to a multiple of 4 words).",
    "The queue depth parameter is rounded up to the next power of two at elaboration time.",
    "Defines the width of `index_port` (rounded up to a power of two).",
    "Defines the width of `select_bus`, which indexes a memory table (rounded up to a power of two at elaboration time).",
    "Defines the width of `page_index`, which addresses a memory bank (rounded up to the next page boundary at compile-time).",
]


@pytest.mark.parametrize("text", SIZING)
def test_static_dimension_alignment_is_not_arithmetic_rounding(text):
    assert not any(item["kind"] == "rounding_mode" for item in extract.extract(text))


@pytest.mark.parametrize("text", [
    "The numeric output is rounded up to the next power of two.",
    "The result is rounded up to a multiple of 8 entries.",
    "The buffer capacity is rounded up to a multiple of 8 entries.",
    "Defines the width of the address register (rounded up to a multiple of 8 bytes as the value of the next address, not its bit width).",
    "Defines the width of the address register, which addresses a memory entry (rounded up to the next byte boundary at runtime).",
    "Defines the width of the address register but also the next address (rounded up to the next byte boundary).",
    "Defines the width of the buffer and the requested byte count (rounded up to the next page boundary).",
    "Defines the width of the bus as well as the input operand (rounded up to a multiple of 8 words).",
    "Defines the width of the output as not a static dimension (rounded up to the next power of two).",
    "Defines the width of `index_bus`, which controls a storage bank in every transaction (rounded up to a power of two).",
    "Defines the width of `address_bus`, which controls `next_address` (rounded up to the next byte boundary).",
    "Incoming addresses must be page-aligned on every request. Defines the width of `dma_addr`, which addresses a memory buffer (rounded up to the next page boundary).",
    "Defines the width of `dma_addr`, which addresses a memory buffer (rounded up to the next page boundary).",
    "Defines the width of `select_bus`, which indexes a memory table (rounded up to a power of two).",
    "Defines the width of `select_bus`, which selects a memory bank (rounded up to a multiple of 8 entries).",
    "Defines the width of `select_bus`, which indexes a memory table (rounded up to a multiple of 8 entries).",
    "Defines the width of `sample_bus`, which controls `runtime_operand` (rounded up to a multiple of 8 words).",
    "Defines the width of `select_bus`, which selects `arbitrary_value` (rounded up to a power of two).",
    "Defines the width of `control_bus`, which controls a storage bank (rounded up to a power of two).",
    "Defines the width of the address register, which addresses an input operand (rounded up to a power of two).",

    "The buffer capacity parameter is rounded up to a multiple of 8 entries on every transaction from the requested operand.",
    "The queue depth parameter is rounded up to the next power of two; at runtime from the requested operand.",
    "Defines the width of the index (rounded up to a power of two) when a sample arrives.",
    "The storage depth constant is rounded up to the next power of two, not its dimension.",
    "The buffer capacity parameter is rounded up to a multiple of 8 entries" + " " * 250 + "per transaction.",

    "Defines the width of `result`, which reports the computed quotient (rounded up to a multiple of 8 words).",
    "Defines the width of `result`, which controls an output value (rounded up to a multiple of 8 words).",
    "Defines the width of `result`, which contains data (rounded up to a power of two).",
    "Parameter TABLE_DEPTH defines the depth of the array, and output y is (rounded up to a multiple of 8 words).",
    "Parameter TABLE_DEPTH defines the depth of the array. Rounding mode: round up.",
    "Round towards positive infinity.",
    "Apply ceiling to the output value.",
])
def test_arithmetic_and_ambiguous_owners_keep_existing_ceiling(text):
    assert "round_ceiling" in {mode for mode, _ in extract._detect_rounding_modes(text)}


@pytest.mark.parametrize("text", [
    SIZING[0] + " The output result is rounded up to the next multiple of 16.",
    SIZING[1].rstrip(".") + "; output result: round towards positive infinity.",
    SIZING[3] + "\nRounding mode: ceiling.",
])
def test_dimension_occurrence_cannot_hide_a_later_explicit_mode(text):
    modes = extract._detect_rounding_modes(text)
    assert len(modes) == 1 and modes[0][0] == "round_ceiling"
    assert modes[0][1] != "rounded up" or text.count("rounded up") == 2


def test_other_arithmetic_modes_and_width_conversion_unchanged():
    text = (SIZING[0] + " Use round-to-nearest even for the signed result. "
            "Use floor rounding for negative quotients. "
            "Truncate the fractional part toward zero.")
    assert {mode for mode, _ in extract._detect_rounding_modes(text)} == {
        "round_to_nearest_even", "round_floor", "round_toward_zero"}


@pytest.mark.parametrize("text,expected", [
    (SIZING[1], 0),
    ("Round towards positive infinity.", 1),
])
def test_existing_strict_consumer_uses_same_distinction(tmp_path, text, expected):
    spec = tmp_path / "spec.md"
    tb = tmp_path / "tb.sv"
    spec.write_text(text)
    tb.write_text("module tb; reg a; initial begin a=0; if(a!==0) $fatal; $finish; end endmodule\n")
    script = Path(extract.__file__).with_name("spec_coverage_check.py")
    result = subprocess.run([sys.executable, str(script), "--spec", str(spec),
                             "--tb", str(tb), "--strict"], text=True, capture_output=True)
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert "round_ceiling" in result.stdout + result.stderr
