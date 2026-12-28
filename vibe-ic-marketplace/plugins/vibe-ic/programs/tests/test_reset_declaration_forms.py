"""Only the modifiers belonging to a reset enter the conformance contract."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _specrtl_common import extract_spec_contract, reset_traits


@pytest.mark.parametrize("text,mode,polarity", [
    ("| `reset` | Input | 1 bit | Asynchronous reset signal, active high |",
     "asynchronous", "active-high"),
    ("| `rst` | 1-bit | input | 同步 reset(**active-high**); 清除輸出 |", None, "active-high"),
    ("| `i_rst` | **同步 reset, active-high**; 清除狀態 |", None, "active-high"),
    ("- **`rst` 同步 reset**, polarity 為 **active-high**(見說明)", None, "active-high"),
    ("| reset_n | **同步 reset, active-LOW**(與舊版 active-HIGH 相反) |", None, "active-low"),
    ("| `rst` | input | 1 | **active-low** |\n| ready | output | 1 | active-high |",
     None, "active-low"),
    ("| reset_polarity | ✓ | **`\"active_low\"`** |\n| reset_synchronicity | ✓ | `\"synchronous\"` |",
     "synchronous", "active-low"),
    ("| Clock and reset | resets: name: rst; polarity: active_high; sync: synchronous; |",
     "synchronous", "active-high"),
    ("- ARESETn : the active-LOW reset. Resume after ARESETn is HIGH. "
     "During reset, while ARESETn is LOW, drive write low.", None, "active-low"),
    ("RESET#    Hardware reset, active low (optional).", None, "active-low"),
    ("RESET_n   Asynchronous device reset (active low), common to the device.",
     "asynchronous", "active-low"),
    ("During shifting hold the active-high functional reset `rst` at 0.", None, "active-high"),
    ("Reset_n is the\n asynchronous BUS reset, active low.", "asynchronous", "active-low"),
    ("| rst | 1-bit | input | 低電位有效（active-low） |", None, "active-low"),
    ("| rst | active_low | synchronous |", "synchronous", "active-low"),
    ("RESET#   active-low (optional).", None, "active-low"),
    ("The reset is asserted asynchronously.", "asynchronous", None),
    ("rst: the active-low input.", None, "active-low"),
    ("Reset is normally active-high.", None, "active-high"),
    ("resets: name: rst; polarity: active_low; sync: asynchronous", "asynchronous", "active-low"),
    ("Reset can be synchronous or asynchronous.", None, None),
    ("Use a synchronous or asynchronous reset.", None, None),
    ("Mixed synchronous\nreset priority, asynchronous reset and falling-edge banks.", None, None),
    ("The explicit active-low synchronous reset is checked. A candidate asynchronous reset fails.",
     None, "active-low"),
    ("The bus is synchronous to the sample rate. Reset clears counters.", None, None),
    ("Synchronous memory channels share the reset input.", None, None),
    ("The peripherals operate synchronously until reset.", None, None),
    ("One source-synchronous clock lane and one reset input.", None, None),
    ("A synchronous serial interface carries data.", None, None),
    ("First byte uses asynchronous framing.", None, None),
    ("The cores halt synchronously after the first event.", None, None),
    ("The first buffer samples an asynchronous ripple counter.", None, None),
    ("| reset | input | 1 | Synchronous reset, active-low enable |", "synchronous", None),
    ("| rst | input | 1 | status is active-low |", None, None),
    ("reset: synchronous reset. The enable is active-low.", "synchronous", None),
    ("The reset is active-high and valid is active-low.", None, "active-high"),
])
def test_reset_declaration_forms(text, mode, polarity):
    contract = extract_spec_contract(text, confirm=False)
    assert (contract.reset_mode, contract.reset_polarity) == (mode, polarity)


def test_explicit_polarity_owns_level_over_release_conditions():
    assert reset_traits("clear_i: active-low reset. After clear_i is high, sample d.",
                        "clear_i") == (None, False)


def test_conformance_rejects_inverted_row_reset(tmp_path):
    from test_spec_conformance_check import run, rules

    spec = "| reset | Input | 1 bit | Asynchronous reset signal, active high |"
    for edge, condition, expected in [("negedge", "!reset", 1), ("posedge", "reset", 0)]:
        rtl = f"""
module unit(input clk, input reset, output reg q);
    always @(posedge clk or {edge} reset)
        if ({condition}) q <= 0; else q <= 1;
endmodule
"""
        result, findings = run(tmp_path, spec, rtl)
        assert result.returncode == expected
        assert ("reset-polarity-spec-mismatch" in rules(findings)) == bool(expected)
