#!/usr/bin/env python3
"""ORGANIC #760 [P1, chip-AGNOSTIC] — spec_coverage_check derived an OVER-STRICT
overflow checklist item. The overflow/signed/byteorder/handshake structural-
keyword loop did a bare `_OVERFLOW_RE.search(spec_text)` bypassing the #743
clause-scoped guard, so a WIDTH-SIZING note "sized to prevent overflow" (a
structural fact about how the design AVOIDS the condition, often carried verbatim
from an RTL inline comment) became a phantom behavioral requirement that
hard-BLOCKed a correct design under --strict.

Fix: `_is_preventive_structural_fact` + a clause-scoped guard on the overflow
kind — a bare preventive/width-sizing clause (prevent/avoid/sized-to/wide-enough
overflow|underflow noun) with NO co-occurring active-handling verb
(saturate/clamp/wrap/clip/round/correct/truncat) is skipped; a real
"saturate to prevent overflow and clamp" is KEPT (the active verb co-occurs).

§4.05 NO-LEAK: an ACTIVE overflow-handling requirement (saturate/clamp/...) whose
TB does not exercise the overflow region must STILL derive the item and BLOCK —
the relaxation suppresses ONLY a bare preventive width-note, never a behavioral
requirement.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_PROGRAMS))
import spec_coverage_check as M  # noqa: E402

_PROG = _PROGRAMS / "spec_coverage_check.py"

_TB_NO_OVERFLOW = (
    "module tb; reg clk; reg [7:0] start_val, step_val; wire [9:0] result;\n"
    "dut u(clk, start_val, step_val, result);\n"
    "initial begin clk=0; start_val=1; step_val=2; #1; $finish; end\n"
    "endmodule\n")


def _run(tmp_path, spec_text, tb_text=_TB_NO_OVERFLOW):
    sp = tmp_path / "spec.md"
    tb = tmp_path / "tb.sv"
    sp.write_text(spec_text)
    tb.write_text(tb_text)
    cp = subprocess.run(
        [sys.executable, str(_PROG), "--spec", str(sp), "--tb", str(tb),
         "--strict"], capture_output=True, text=True)
    return cp.returncode, cp.stdout + cp.stderr


# ── (a) NEW-PATH: a preventive width-sizing note is not a behavioral item ─────
def test_760_preventive_helper():
    assert M._is_preventive_structural_fact(
        "the output is sized to prevent overflow", "overflow") is True
    # an active-handling verb in the same clause keeps the requirement.
    assert M._is_preventive_structural_fact(
        "must saturate to prevent overflow and clamp", "overflow") is False


def test_760_sized_to_prevent_overflow_no_phantom(tmp_path):
    rc, out = _run(
        tmp_path,
        "# Arithmetic progression generator\nThe output `result` is "
        "WIDTH_OUT_VAL bits wide, sized to prevent overflow. The generator "
        "emits `result` = start + i*step for i in 0..SEQ_LEN-1.\n")
    assert rc == 0, out
    assert "spec-coverage ok" in out


# ── (b) §4.05 NEGATIVE NO-LEAK: active saturation uncovered still BLOCKs ──────
def test_760_noleak_active_saturate_uncovered_still_blocks(tmp_path):
    rc, out = _run(
        tmp_path,
        "# Saturating counter\nThe counter must saturate to prevent overflow "
        "and clamp `q` at the maximum value.\n")
    assert rc == 1, out
    assert "overflow" in out.lower() or "saturat" in out.lower()


def test_760_noleak_plain_overflow_requirement_uncovered_still_blocks(tmp_path):
    rc, out = _run(
        tmp_path,
        "# Adder\nOn overflow the output `sum` wraps around to zero. The design "
        "handles overflow by wrapping.\n")
    assert rc == 1, out
    assert "overflow" in out.lower()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# Neutral independent combinational arithmetic witnesses. Native simulation
# remains the deciding functional result; this only verifies exercised regions.
_SUM = "module Add(input [2:0] a,b, output [2:0] y); assign y=a+b; endmodule"
_SUM_TB = "module tb; reg [2:0] a,b; wire [2:0] y; Add dut(.a(a),.b(b),.y(y)); initial begin "
_SUM_HIGH = "a=3'd7; b=3'd1; #1; if(y !== 3'd0) $fatal(1); "
_SUM_IN = "a=3'd1; b=3'd2; #1; if(y !== 3'd3) $fatal(1); "
_CLAMP = ("module Clip(input signed [4:0] x, output reg signed [2:0] y); "
          "always @* begin if(x > 3) y=3; else if(x < -4) y=-4; else y=x; end endmodule")
_CLAMP_TB = "module tb; reg signed [4:0] x; wire signed [2:0] y; Clip dut(.x(x),.y(y)); initial begin "
_CLAMP_LOW = "x=-5; #1; if(y !== 3'sb100) $fatal(1); "
_CLAMP_HIGH = "x=5; #1; if(y !== 3'sd3) $fatal(1); "
_CLAMP_IN = "x=1; #1; if(y !== 3'sd1) $fatal(1); "


@pytest.mark.parametrize("kind,rtl,header,body,covered", [
    ("overflow", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, True),
    ("overflow", _SUM, _SUM_TB, _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB, _SUM_HIGH, False),
    ("overflow", _SUM, _SUM_TB, _SUM_IN + 'if(a<b) $display("ok"); ', False),
    ("overflow", _SUM, _SUM_TB, _SUM_HIGH.replace("#1;", "") + _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB, _SUM_HIGH.replace("$fatal", "$display") + _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB, _SUM_HIGH.replace("3'd0)", "3'd1)") + _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB.replace("reg [2:0]", "reg [1:0]"), _SUM_HIGH + _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB.replace(".b(b)", ".b(a)"), _SUM_HIGH + _SUM_IN, False),
    ("overflow", _SUM, _SUM_TB, _SUM_IN + "// a=7; b=1; if(y !== 0) $fatal(1);\n", False),
    ("overflow", _SUM, _SUM_TB, "a=7; b=1; #1; force y=0; " + _SUM_IN, False),
    ("saturation", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, True),
    ("saturation", _CLAMP, _CLAMP_TB, _CLAMP_IN, False),
    ("saturation", _CLAMP, _CLAMP_TB, _CLAMP_HIGH + _CLAMP_IN, False),
    ("saturation", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH, False),
    ("saturation", _CLAMP, _CLAMP_TB, _CLAMP_LOW.replace("3'sb100", "3'sb101") + _CLAMP_HIGH + _CLAMP_IN, False),
    ("overflow", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, True),
])
def test_literal_arithmetic_regions_are_bound_and_checked(kind, rtl, header, body, covered):
    evidence = ("Clamp signed input below -4 or above 3 to its limits." if "Clip" in rtl
                else "The unsigned 3-bit sum wraps on overflow at its output width.")
    item = M.ChecklistItem(kind, evidence, evidence, coverage_tokens=[kind])
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is covered, item.coverage_note


@pytest.mark.parametrize("token,evidence", [
    ("saturation", "The output saturates on overflow."),
    ("rounding", "The output rounds the result."),
    ("underflow", "The output handles underflow."),
])
def test_positive_sum_vectors_do_not_cover_a_different_arithmetic_obligation(token, evidence):
    item = M.ChecklistItem("overflow", evidence, evidence, coverage_tokens=[token])
    M.attribute_coverage([item], _SUM_TB + _SUM_HIGH + _SUM_IN + "$finish; end endmodule", [], rtl_text=_SUM)
    assert item.covered is False


@pytest.mark.parametrize("rtl,header,body", [
    (_SUM.replace("input [2:0]", "input signed [2:0]"), _SUM_TB, _SUM_IN + "if(a<b) $display(1); "),
    (_SUM.replace("a+b", "a-b"), _SUM_TB, _SUM_IN + "if(a<b) $display(1); "),
    (_SUM, _SUM_TB, "for(integer i=0;i<8;i=i+1) begin a=i; b=1; #1; end "),
    (_CLAMP, _CLAMP_TB.replace("reg signed", "reg"), _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN),
])
def test_unproven_source_or_dynamic_stimulus_cannot_earn_arithmetic_region(rtl, header, body):
    item = M.ChecklistItem("overflow", "Handle overflow.", "Handle overflow.", coverage_tokens=["overflow"])
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is False
    assert "no measured bound" in item.coverage_note


@pytest.mark.parametrize("sentence,rtl,header,body,covered", [
    ("On overflow, saturate the output at its maximum.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, wrap the unsigned 3-bit sum at its output width.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, True),
    ("On overflow, wrap around.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, False),
    ("On overflow, saturate the signed output below -4 or above 3 to its limits.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, True),
    ("On overflow, saturate the signed output below -4 or above 3 to its limits, never wrap.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, True),
    ("On overflow, saturate or wrap the output.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, saturate or wrap the output.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, False),
    ("On overflow, handle the output.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, wrap the output. On overflow, saturate the output.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
])
def test_original_sentence_action_cannot_be_replaced_by_a_candidate(sentence, rtl, header, body, covered):
    item, = [x for x in M.extract_checklist(sentence) if x.kind == "overflow"]
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is covered, item.coverage_note


@pytest.mark.parametrize("sentence,rtl,header,body,covered", [
    ("On overflow, wrap modulo 16.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, wrap the unsigned 3-bit sum modulo 8.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, True),
    ("On overflow, wrap modulo sixteen.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, saturate below -2 or above 1.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, False),
    ("On overflow and underflow, saturate signed output below -4 or above 3.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN, True),
    ("On overflow and underflow, wrap modulo eight.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
    ("On overflow, set wrap_flag.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN, False),
])
def test_explicit_numeric_source_limits_and_named_flags(sentence, rtl, header, body, covered):
    item, = [x for x in M.extract_checklist(sentence) if x.kind == "overflow"]
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is covered, item.coverage_note


@pytest.mark.parametrize("sentence,rtl,header,body", [
    ("On overflow, wrap the 4-bit unsigned sum.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, wrap the unsigned 4-bit sum modulo 8.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, wrap the signed 3-bit sum modulo 8.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, wrap the unsigned 3-bit sum modulo (sixteen).", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, wrap modulo eight.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, wrap the unsigned 3-bit sum modulo 8 with carry flag.", _SUM, _SUM_TB, _SUM_HIGH + _SUM_IN),
    ("On overflow, saturate the signed output below minus two or above one.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN),
    ("On overflow, saturate the signed 4-bit output below -4 or above 3.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN),
    ("On overflow, saturate the unsigned output below -4 or above 3.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN),
    ("On overflow, saturate the signed foreign_input below -4 or above 3.", _CLAMP, _CLAMP_TB, _CLAMP_LOW + _CLAMP_HIGH + _CLAMP_IN),
])
def test_unparsed_or_conflicting_source_qualifier_cannot_credit_direct_witness(sentence, rtl, header, body):
    item, = [x for x in M.extract_checklist(sentence) if x.kind == "overflow"]
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is False, item.coverage_note


@pytest.mark.parametrize("sentence", [
    "On overflow, saturate the signed output below -2 or above 1.",
    "On overflow, saturate the unsigned output below -4 or above 3.",
    "On overflow, saturate the signed foreign_input below -4 or above 3.",
    "On overflow, saturate the signed output below -4 or above 3.",
    "Implement a three-bit saturating counter.",
])
def test_combinational_clamp_cannot_borrow_unrelated_reference_counter(sentence):
    rtl = _CLAMP
    tb = ("module tb; reg signed [4:0] x; wire signed [2:0] y; integer ref; "
          "Clip dut(.x(x),.y(y)); initial begin ref=0; if(ref < 3) ref=ref+1; "
          "if(ref > 0) ref=ref-1; x=0; #1; if(y !== ref) $fatal(1); $finish; end endmodule")
    for item in M.extract_checklist(sentence):
        if item.kind in ("overflow", "saturation"):
            M.attribute_coverage([item], tb, [], rtl_text=rtl)
            assert item.covered is False, item.coverage_note


@pytest.mark.parametrize("sentence", [
    "On overflow, round to nearest, ties to even.",
    "On overflow, truncate the signed output to four bits.",
    "Rounding requires ties to even.",
])
def test_direct_sum_cannot_borrow_unrelated_rounding_equality(sentence):
    tb = _SUM_TB + 'a=1; b=1; #1; if(a==b) $display("ok"); if(y!==2) $fatal(1); $finish; end endmodule'
    for item in M.extract_checklist(sentence):
        if item.kind == "overflow":
            M.attribute_coverage([item], tb, [], rtl_text=_SUM)
            assert item.covered is False, item.coverage_note


@pytest.mark.parametrize("decl", ["reg [2:0] STATE; reg [1:0] state;", "reg [1:0] state; reg [2:0] STATE;"])
def test_counter_scope_uses_exact_case_sensitive_state_width(decl):
    rtl = ("module C(input clk,input up,output wire y); " + decl +
           " always @(posedge clk) begin if(up) state<=state+1; "
           "else state<=state-1; end assign y=state[1]; endmodule")
    tb = ("module tb; reg clk=0,up=1; wire y; reg [2:0] ref=0; "
          "C dut(.clk(clk),.up(up),.y(y)); initial begin if(ref<7) ref=ref+1; "
          "if(ref>0) ref=ref-1; #1;if(y!==ref[1]) $fatal(1); $finish; end endmodule")
    items = [item for item in M.extract_checklist("Design a 3-bit saturating counter.")
             if item.kind in ("overflow", "saturation")]
    assert items
    for item in items:
        M.attribute_coverage([item], tb, [], rtl_text=rtl)
        assert item.covered is False, item.coverage_note


def test_exact_uppercase_counter_state_keeps_existing_valid_witness():
    import re
    from test_native_review_coverage_forms import COUNTER_PROMPT, COUNTER_RTL, reference_tb
    upper = lambda text: re.sub(r"\bcount\b", "COUNT", text)
    prompt, rtl, tb = map(upper, (COUNTER_PROMPT, COUNTER_RTL, reference_tb()))
    items = [item for item in M.extract_checklist(prompt) if item.kind in ("overflow", "saturation")]
    assert items
    for item in items:
        M.attribute_coverage([item], tb, [], rtl_text=rtl)
        assert item.covered is True, item.coverage_note


def test_direct_sum_exact_case_distinct_formals_and_actuals():
    rtl = _SUM.replace("a,b", "a,A").replace("a+b", "a+A")
    header = _SUM_TB.replace("a,b", "a,A").replace(".b(b)", ".A(A)")
    body = (_SUM_HIGH + _SUM_IN).replace("b=", "A=")
    item = M.ChecklistItem("overflow", "Unsigned 3-bit sum wraps modulo 8.", "Unsigned 3-bit sum wraps modulo 8.",
                           coverage_tokens=["overflow"])
    M.attribute_coverage([item], header + body + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is True, item.coverage_note
    M.attribute_coverage([item], header + body.replace("A=", "a=") + "$finish; end endmodule", [], rtl_text=rtl)
    assert item.covered is False


@pytest.mark.parametrize("bounds,index,expected", [
    ("2:0", 3, False), ("2:0", 99, False), ("2:0", 1, True), ("2:0", 2, True),
    ("4:2", 1, False), ("4:2", 4, True), ("2:4", 5, False), ("2:4", 2, True),
])
def test_counter_observer_is_an_actual_declared_state_bit(bounds, index, expected):
    rtl = ("module C(input clk,input up,output wire y); "
           f"reg [{bounds}] state; always @(posedge clk) begin if(up) state<=state+1; "
           f"else state<=state-1; end assign y=state[{index}]; endmodule")
    items = [item for item in M.extract_checklist("Design a 3-bit saturating counter.")
             if item.kind in ("overflow", "saturation")]
    assert items
    for item in items:
        assert M._explicit_saturation_counter(item, rtl) is expected
        if not expected:
            tb = ("module tb; reg clk=0,up=1; wire y; reg [2:0] ref=0; "
                  "C dut(.clk(clk),.up(up),.y(y)); initial begin if(ref<7) ref=ref+1; "
                  "if(ref>0) ref=ref-1; #1;if(y!==ref[1]) $fatal(1); $finish; end endmodule")
            M.attribute_coverage([item], tb, [], rtl_text=rtl)
            assert item.covered is False, item.coverage_note
