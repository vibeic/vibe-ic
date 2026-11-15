#!/usr/bin/env python3
"""comb_advanced `_neighbour_vector` must emit each output at its DECLARED port
range, not a normalized full-width [N-1:0].

The VerilogEval neighbour-vector prompt has two twins:
  - full-width twin: declares out_both/out_any/out_different all [N-1:0]
    (boundary don't-care bit present, driven to 0);
  - boundary-omitted twin: declares out_both[N-2:0] and out_any[N-1:1]
    (the edge don't-care bit is OUTSIDE the port range).

Emitting full-width [N-1:0] for an out_any[N-1:1] port mis-aligns: the body's
LSB 0-bit lands at the hidden TB's bit 1 (the TB connects an [N-1:1] net LSB-
first), corrupting every bit -> functional_mismatch (Prob092/094 on VE-Human).
This pins the declared-range-preserving emit for BOTH twins.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))

import deterministic_emit_chain as chain  # noqa: E402

_BODY = (
    "(1) out_both[i] = in[i] and its neighbour to the LEFT (higher index). "
    "out_both[98] uses in[98] and in[99]; out_both[99] is obvious so we don't "
    "need it.\n"
    "(2) out_any[i] = in[i] OR its neighbour to the RIGHT (lower index). "
    "out_any[0] don't need.\n"
    "(3) out_different[i] = in[i] XOR neighbour to the left, WRAP around.\n"
)


def _header_twin():
    return (
        "module TopModule (\n"
        "  input [99:0] in,\n"
        "  output [98:0] out_both,\n"
        "  output [99:1] out_any,\n"
        "  output [99:0] out_different\n"
        ");\n" + _BODY
    )


def _bullet_twin():
    return (
        "module TopModule (input [99:0] in, output [99:0] out_both, "
        "output [99:0] out_any, output [99:0] out_different);\n"
        " - output out_both (100 bits)\n - output out_any (100 bits)\n" + _BODY
    )


def _decl(rtl, name):
    m = re.search(r'output\s+(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?' + name, rtl)
    assert m, f"no output decl for {name} in:\n{rtl}"
    return (int(m.group(1)), int(m.group(2))) if m.group(1) else ("scalar", "scalar")


def test_boundary_omitted_twin_declares_offset_ranges():
    ins = [("in", 100)]
    outs = [("out_both", 99), ("out_any", 99), ("out_different", 100)]
    _, rtl = chain.try_emit(_header_twin(), top="TopModule")
    assert rtl is not None
    assert _decl(rtl, "out_both") == (98, 0)        # [98:0], not [99:0]
    assert _decl(rtl, "out_any") == (99, 1)         # [99:1], not [99:0]
    assert _decl(rtl, "out_different") == (99, 0)
    # out_any body must NOT prepend the boundary 0 (it would land at bit 1)
    assignment = re.search(r"assign\s+out_any\s*=\s*([^;]+)", rtl)
    assert assignment and "1'b0" not in assignment.group(1)


def test_full_width_twin_keeps_full_range_and_boundary():
    ins = [("in", 100)]
    outs = [("out_both", 100), ("out_any", 100), ("out_different", 100)]
    _, rtl = chain.try_emit(_bullet_twin(), top="TopModule")
    assert rtl is not None
    assert _decl(rtl, "out_both") == (99, 0)
    assert _decl(rtl, "out_any") == (99, 0)
    # full-width keeps the boundary 0 bits
    assert "1'b0" in rtl


def test_negated_neighbor_rule_is_not_plain_and():
    source = _bullet_twin().replace("and its neighbour", "and NOT its neighbour")
    assert chain.try_emit(source, top="TopModule") == (None, None)


def test_inverse_of_neighbor_and_is_not_plain_and():
    source = _bullet_twin().replace(
        "out_both[i] = in[i] and its neighbour to the LEFT (higher index).",
        "out_both[i] is the inverse of (in[i] and its neighbour to the LEFT (higher index)).")
    assert chain.try_emit(source, top="TopModule") == (None, None)


@pytest.mark.parametrize("clause", [
    "All values of out_both must be inverted after the above computation.",
    "Then complement all the results.",
    "\n- output out_both must be inverted after the above computation.",
])
def test_unconsumed_output_modifiers_decline(clause):
    assert chain.try_emit(_bullet_twin() + clause, top="TopModule") == (None, None)


@pytest.mark.parametrize("omitted", [False, True])
def test_source_neighbor_relations_exhaustive_small_domain(tmp_path, omitted):
    source = (_header_twin() if omitted else _bullet_twin())
    source = source.replace("99", "3").replace("98", "2").replace("100", "4")
    _, rtl = chain.try_emit(source, top="TopModule")
    assert rtl is not None
    design, bench, simulation = (tmp_path / name for name in ("dut.sv", "tb.sv", "sim"))
    design.write_text(rtl)
    both_range, any_range = ("[2:0]", "[3:1]") if omitted else ("[3:0]", "[3:0]")
    observed_any = "(out_any << 1)" if omitted else "out_any"
    bench.write_text(f"""module check;
reg [3:0] in; wire {both_range} out_both; wire {any_range} out_any;
wire [3:0] out_different; integer value;
TopModule dut(.*);
initial begin for(value=0;value<16;value=value+1) begin
in=value; #1;
if((out_both & 7)!==((value & (value>>1)) & 7)) $fatal(1,"AND-left");
if(({observed_any} & 14)!==((value | (value<<1)) & 14)) $fatal(1,"OR-right");
if(out_different!==(in ^ {{in[0],in[3:1]}})) $fatal(1,"XOR-left-wrap");
end $display("NEIGHBOR_SOURCE_PASS=16"); $finish; end endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-s", "check", "-o", str(simulation),
                    str(design), str(bench)], check=True, capture_output=True, text=True)
    run = subprocess.run(["vvp", str(simulation)], check=True, capture_output=True, text=True)
    assert "NEIGHBOR_SOURCE_PASS=16" in run.stdout
