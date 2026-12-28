"""A stated reset must be implemented as written or left for the author."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import record_prompt_context_bridge as bridge
from _specrtl_common import reset_traits


SERIES = ("3-bit Fibonacci generator. Inputs clk, rst. Outputs fib_out, overflow_flag. "
          "Update each clock. Auto-restart on overflow.")
SORTER = ("ascending bubble sort. N (default is 1). WIDTH (default is 4). No early termination. "
          "Latency N*(N-1)+2. Inputs clk, rst, start, [N*WIDTH-1:0] in_data. "
          "Outputs done (one cycle), [N*WIDTH-1:0] out_data.")
ENCODER = ('convolutional encoder. The constraint length (K) is fixed at 3. '
           'The generator polynomial g1 is "111" and g2 is "101". Inputs: clk, rst, data_in. '
           'Outputs: encoded_bit1, encoded_bit2.')
DIE = ("digital dice roller for a 6-sided die. Inputs clk, reset, button. "
       "The counter cycles 1 to 6 while button is HIGH and holds when LOW. "
       "Output dice_value. The FSM has IDLE and ROLLING states.")


def emit(body, clause):
    return bridge.solve({"input": {"prompt": f"Design a module named `unit` for {body} {clause}"}})


@pytest.mark.parametrize("body,supported,unsupported", [
    (SERIES, "synchronous", "asynchronous"),
    (SORTER, "asynchronous", "synchronous"),
    (ENCODER, "asynchronous", "synchronous"),
    (DIE, "asynchronous", "synchronous"),
])
def test_fixed_reset_mode(body, supported, unsupported):
    rtl = emit(body, f"{supported} active-high reset.")
    assert rtl and emit(body, "Active-high reset.") == rtl
    assert emit(body, f"{unsupported} active-high reset.") is None
    assert emit(body, f"{supported} reset. Reset is {unsupported}.") is None
    assert emit(body, "Reset can be synchronous or asynchronous.") is None
    assert emit(body, "Reset timing remains provisionally synchronous.") is None
    assert emit(body, "Reset polarity remains provisionally active-low.") is None
    assert emit(body, f"Reset and {unsupported} active-low status.") == rtl


@pytest.mark.parametrize("ports,body,level", [
    ("", "4-bit Johnson counter. Q[0] is the least significant bit.", "low"),
    ("", "4-bit ring counter. Output 0001 shifts to the next bit.", "high"),
    ("input en, ", "A counter counting from 0 to 9. Pause when en is low.", "high"),
])
def test_async_counter_declines_sync(ports, body, level):
    from counter_advanced_synth import synth

    text = f"module unit(input clk, input reset, {ports}output [3:0] q);\n{body} "
    assert synth(text + f"Asynchronous active-{level} reset.", "unit")
    assert synth(text + f"Synchronous active-{level} reset.", "unit") is None
    assert synth(text + f"Reset is synchronous at each clock edge, active-{level}.", "unit") is None


@pytest.mark.parametrize("tail", ["at the rising clock edge", "with priority over data",
                                  "during initialization", "by default", "for this module"])
def test_direct_reset_predicate(tail):
    import canonical_primitive_synth as canonical
    import cvdp_complete_extract
    import phase1_port_extract

    text = f"Synchronous reset. rst is active-low {tail}."
    assert reset_traits(text, "rst", default_high=True) == (False, False)
    assert canonical.extract_stated_reset_poles(text) == {"sync_reset", "active_low_reset"}
    assert cvdp_complete_extract._reset_semantics(text, ["clk", "rst"])["polarity"] == "active_low"
    assert phase1_port_extract.extract(text)["reset"]["polarity"] == "active_low"
    assert emit(SERIES, text) == emit(SERIES, "Synchronous active-low reset.")


@pytest.mark.parametrize("text,expected", [
    ("rst_n is active-high with priority over enable.", (True, True)),
    ("rst_n is not active-high.", (True, None)),
    ("rst_n is not synchronous.", (None, False)),
    ("Reset polarity remains provisionally active-high.", (True, None)),
    ("Reset timing is provisionally synchronous.", (None, False)),
    ("Reset and an active-high enable.", (True, False)),
    ("Reset, enable is active-high.", (True, False)),
    ("Reset is synchronous and status is active-high.", (False, False)),
    ("Reset is synchronous and active-high at the sampling edge.", (False, True)),
    ("Reset is synchronous. Reset is asynchronous with priority.", (None, False)),
    ("Reset is active-high at the edge. Reset is active-low with priority.", (True, None)),
])
def test_only_missing_traits_default(text, expected):
    assert reset_traits(text, "rst_n", default_async=True, default_high=False) == expected


def test_unresolved_handshake_reset():
    import canonical_primitive_synth as canonical
    from test_canonical_primitive_synth import _elastic_desc

    desc = _elastic_desc("rst_n", "Active low reset.", "", " [7:0]")
    assert not canonical.extract_handshake_contract(desc).unresolved
    for extra in ("Reset can be synchronous or asynchronous.",
                  "Reset timing remains provisionally synchronous."):
        assert canonical.extract_handshake_contract(desc + extra).unresolved


@pytest.mark.skipif(not shutil.which("iverilog"), reason="Icarus unavailable")
def test_series_reset_at_clock(tmp_path):
    rtl = emit(SERIES, "Synchronous reset. rst is active-low at the rising clock edge.")
    assert rtl
    (tmp_path / "unit.sv").write_text(rtl + """
module tb;
    reg clk=0, rst=0;
    unit dut(.clk(clk), .rst(rst));
    initial begin
        #1 clk=1; #1; if (dut.fib_out !== 0) $fatal(1,"reset");
        clk=0; rst=1; #1 clk=1; #1; if (dut.fib_out !== 1) $fatal(1,"advance");
        clk=0; #1 rst=0; #1; if (dut.fib_out !== 1) $fatal(1,"early clear");
        clk=1; #1; if (dut.fib_out !== 0) $fatal(1,"clear");
        $finish;
    end
endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-s", "tb", "unit.sv"], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "a.out"], cwd=tmp_path, check=True)


@pytest.mark.parametrize("suffix", ["Reset is synchronous at the clock edge.",
                                    "Reset is active-high with priority over data."])
def test_divider_rejects_contradictory_reset(suffix):
    import canonical_primitive_synth as canonical
    from test_canonical_primitive_synth import _INLINE_POS

    shape = "unsigned_iterative_restoring_divider"
    desc = _INLINE_POS[shape]
    assert canonical.detect_shape(desc) == shape
    assert canonical.detect_shape(desc + suffix) is None


def test_product_rejects_contradictory_reset():
    from test_public_arithmetic_and_clock_contracts import sequential_product_prompt, chain

    desc = sequential_product_prompt(3, 5, True)
    assert chain.try_emit_ex(desc, top="product_unit")[0] == "arithmetic"
    assert not chain.try_emit_ex(desc + "Reset is synchronous.", top="product_unit")[1]


@pytest.mark.parametrize("body", [SERIES, SORTER, ENCODER, DIE])
def test_named_reset_is_not_shortened(body):
    text = body.replace("rst", "rst_n").replace("reset", "rst_n")
    rtl = emit(text, "rst_n is active-high with priority over data.")
    assert rtl and "if (rst_n)" in rtl
    assert emit(text, "rst_n polarity remains provisionally active-high.") is None
    assert emit(text, "rst_n timing remains provisionally synchronous.") is None


@pytest.mark.parametrize("clause,expected", [
    ("Reset is active-low and possibly asynchronous.", (None, False)),
    ("Reset is asynchronous when asserted and synchronous when released.", (None, True)),
    ("Reset is synchronous, and must be active-low.", (False, False)),
    ("Reset, which is active-low at the clock, clears q.", (False, False)),
    ("Reset is not an active-low reset.", (False, None)),
    ("Reset is active-low with an asynchronous status pin.", (False, False)),
    ("An asynchronous input is cleared by reset.", (False, True)),
    ("Reset is active-low. Reset may instead be active-high.", (False, None)),
])
def test_dependent_reset_clauses(clause, expected):
    assert reset_traits(clause, default_async=False, default_high=True) == expected


@pytest.mark.parametrize("text,expected", [
    ("Reset, a possibly asynchronous input.", (None, True)),
    ("The external reset with uncertain active-low polarity.", (False, None)),
    ("Active-low is the polarity of rst.", (False, False)),
    ("An active-low auxiliary control rst is present.", (False, None)),
    ("Asynchronous system reset.", (True, True)),
    ("rst is asserted at a low level.", (False, False)),
    ("rst: low-active synchronous reset.", (False, False)),
])
def test_unplaced_reset_qualifier_does_not_take_opposite_default(text, expected):
    assert reset_traits(text, "rst", default_async=False, default_high=True) == expected


@pytest.mark.parametrize("clause,expected", [
    ("rst is active-low: clear all registers.", (False, False)),
    ("rst is asynchronous: clear all registers.", (True, True)),
    ("Reset polarity is undecided.", (False, None)),
    ("Reset mode is unspecified.", (None, True)),
])
def test_named_trait_cannot_vanish(clause, expected):
    assert reset_traits(clause, "rst", default_async=False, default_high=True) == expected
