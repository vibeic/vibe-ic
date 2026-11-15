"""Lowest-set-bit rendering requires a complete supplied interface and timing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_PROG = Path(__file__).resolve().parents[1]
if str(_PROG) not in sys.path:
    sys.path.insert(0, str(_PROG))

import firstbit_synth as S  # noqa: E402
from _hostpaths import corpus_path  # noqa: E402

_DATASET = corpus_path("_extbench/cvdp_open_v110/"
                       "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl")

_PROMPT = """Build a lowest set bit decoder. One-cycle output latency on the
rising edge of Clk. Synchronous active-high reset: reset all outputs to zero.
Out_Valid follows In_Valid. Out_Found is high when any bit is set.
For zero input the index is zero.
module decode_firstbit(input Clk, input Rst, input [31:0] In_Data,
input In_Valid, output [4:0] Out_FirstBit, output Out_Found, output Out_Valid);
endmodule
"""


def _rec(top, prompt, *, ctx=None):
    return {
        "id": f"test_{top}",
        "input": {"prompt": prompt, "context": ctx or {}},
        "output": {"response": "", "context": {f"rtl/{top}.sv": ""}},
        "harness": {"files": {"src/.env": f"TOPLEVEL        = {top}\n"}},
    }


def test_emit_shape_and_width():
    rtl = S.solve(_rec("decode_firstbit", _PROMPT))
    assert rtl is not None
    assert "module decode_firstbit" in rtl
    assert "input [32-1:0] In_Data" in rtl
    assert "output reg [5-1:0] Out_FirstBit" in rtl   # ceil(log2(32))
    # lowest-set-bit: scan high->low so the LOWEST index wins last
    assert "for (i = 32-1; i >= 0; i = i - 1)" in rtl
    assert "Out_Valid <= In_Valid" in rtl


def test_general_not_overfit_width():
    p = _PROMPT.replace("[31:0]", "[15:0]").replace("[4:0]", "[3:0]")
    rtl = S.solve(_rec("decode_firstbit", p))
    assert "input [16-1:0] In_Data" in rtl
    assert "output reg [4-1:0] Out_FirstBit" in rtl   # ceil(log2(16))


def test_skip_mshr_false_fire():
    """The MSHR prompt says 'index of the first mshr entry' — must NOT fire."""
    p = ("Design an MSHR (miss-status holding register). `fill_id`: index of the "
         "first mshr entry corresponding to the fill request.")
    assert S.solve(_rec("MSHR", p)) is None


def test_skip_highest_bit_variant():
    p = _PROMPT.replace("lowest set bit", "highest set bit")
    assert S.solve(_rec("decode_firstbit", p)) is None


def test_skip_modify_partial():
    p = _PROMPT + " Complete the given partial code; retain the already written part."
    assert S.solve(_rec("decode_firstbit", p)) is None


def test_skip_with_context():
    assert S.solve(_rec("d", _PROMPT, ctx={"rtl/x.sv": "module x;"})) is None


def test_dataset_mshr_negative_cases_when_present():
    if not _DATASET.exists():
        pytest.skip("dataset not present")
    recs = {json.loads(line)["id"]: json.loads(line) for line in _DATASET.read_text().splitlines()}
    for mid in ("MSHR_0001", "MSHR_0008"):
        record = recs.get(f"cvdp_copilot_{mid}")
        if record is not None:
            assert S.solve(record) is None, f"{mid} should SKIP"
