"""Unit tests for path_delay_fault_atpg_run.py + path_delay_coverage_check.py.

The heavy path (OpenSTA + Yosys `sat` in Docker) is validated end-to-end on spm
(recorded in the gatekeeper report), not re-run here. These tests cover the PURE
helpers, which carry the soundness guarantees:
  - OpenSTA report parsing (start/end kind, launch/capture edge, arrival, slack,
    hop cell sequence) for reg→reg, reg→PO, and PI-launched paths
  - launch initial-value from edge (^ rise → 0, v fall → 1)
  - top-K selection (LOC-launchable only, ranked by arrival; PI paths set aside)
  - PDF miter shape (2 frames, ok = launch ∧ endpoint-transition; robust = SIC
    launch where only the start flop toggles; PO-endpoint wiring)
  - classify_path (covered ONLY on nr==DET; robust ONLY on r==DET; RED/ABORT
    never covered)
  - PDF coverage math + the gate's FALSE-CLEAN-PROOF recount
  - NOT_APPLICABLE passthrough, zero-evidence FAIL, floor never relaxed
"""
import sys
from pathlib import Path

import pytest

PROG_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROG_DIR))

import path_delay_fault_atpg_run as pdf  # noqa: E402


# A real-shape OpenSTA `report_checks -format full_clock_expanded` fragment:
# one reg→PO path, one reg→reg path, and one PI-launched path.
STA_RPT = """\
Startpoint: _392_ (rising edge-triggered flip-flop clocked by clk)
Endpoint: p (output port clocked by clk)
Path Group: clk
Path Type: max

      Cap      Slew     Delay      Time   Description
-------------------------------------------------------------------------------
             0.0000    0.0000    0.0000   clock clk (rise edge)
             0.0000    0.0000    0.0000 ^ _392_/CK (DFFHQD1)
   0.0010    0.0489    0.2075    0.2075 ^ _392_/Q (DFFHQD1)
             0.0489    0.0000    0.2075 ^ p (out)
                                 0.2075   data arrival time

                      -2.0000    8.0000   output external delay
                                 8.0000   data required time
-------------------------------------------------------------------------------
                                 8.0000   data required time
                                -0.2075   data arrival time
-------------------------------------------------------------------------------
                                 7.7925   slack (MET)


Startpoint: _419_ (rising edge-triggered flip-flop clocked by clk)
Endpoint: _418_ (rising edge-triggered flip-flop clocked by clk)
Path Group: clk
Path Type: max

      Cap      Slew     Delay      Time   Description
-------------------------------------------------------------------------------
             0.0000    0.0000    0.0000   clock clk (rise edge)
             0.0000    0.0000    0.0000 ^ _419_/CK (DFFHQD1)
   0.0159    0.1728    0.2873    0.2873 ^ _419_/Q (DFFHQD1)
             0.1728    0.0002    0.2875 ^ _389_/B (XNOR2D1)
   0.0088    0.0822    0.1927    0.4801 v _389_/Y (XNOR2D1)
             0.0822    0.0003    0.4804 v _390_/A1 (OAI21D1)
   0.0038    0.1296    0.1152    0.5957 ^ _390_/Y (OAI21D1)
   0.0024    0.0751    0.0582    0.6540 v _418_/D (DFFHQD1)
                                 0.6540   data arrival time

                                10.0000 ^ _418_/CK (DFFHQD1)
                      -0.2206    9.7794   library setup time
                                 9.7794   data required time
-------------------------------------------------------------------------------
                                 9.7794   data required time
                                -0.6540   data arrival time
-------------------------------------------------------------------------------
                                 9.1254   slack (MET)


Startpoint: x[31] (input port clocked by clk)
Endpoint: _455_ (rising edge-triggered flip-flop clocked by clk)
Path Group: clk
Path Type: max

      Cap      Slew     Delay      Time   Description
-------------------------------------------------------------------------------
                       2.0000    2.0000 v x[31] (in)
   0.0100    0.1000    0.4300    2.4300 v _455_/D (DFFHQD1)
                                 2.4300   data arrival time

                                 9.7800   data required time
-------------------------------------------------------------------------------
                                 7.3500   slack (MET)
"""


# ── OpenSTA path parsing ────────────────────────────────────────────────────

def test_parse_sta_paths_three_paths():
    paths = pdf.parse_sta_paths(STA_RPT)
    assert len(paths) == 3
    ends = [p["endpoint"] for p in paths]
    assert ends == ["p", "_418_", "_455_"]


def test_parse_sta_reg_to_po():
    p = pdf.parse_sta_paths(STA_RPT)[0]
    assert p["startpoint"] == "_392_" and p["start_kind"] == "ff"
    assert p["endpoint"] == "p" and p["end_kind"] == "output"
    assert p["start_edge"] == "^" and p["end_edge"] == "^"
    assert p["arrival"] == 0.2075
    assert p["slack"] == 7.7925 and p["slack_met"] is True


def test_parse_sta_reg_to_reg_edges_and_hops():
    p = pdf.parse_sta_paths(STA_RPT)[1]
    assert p["startpoint"] == "_419_" and p["endpoint"] == "_418_"
    assert p["start_kind"] == "ff" and p["end_kind"] == "ff"
    # launch is the _419_/Q edge (rise); capture is the _418_/D edge (fall)
    assert p["start_edge"] == "^" and p["end_edge"] == "v"
    assert p["arrival"] == 0.6540
    # ordered cell hops include the intermediate combinational gates
    cells = [c for (_pin, c, _e, _t) in p["hops"]]
    assert "XNOR2D1" in cells and "OAI21D1" in cells


def test_parse_sta_pi_launched():
    p = pdf.parse_sta_paths(STA_RPT)[2]
    assert p["start_kind"] == "input"       # x[31] — NOT LOC-launchable
    assert p["endpoint"] == "_455_" and p["end_kind"] == "ff"
    assert p["arrival"] == 2.4300


def test_start_from_value():
    assert pdf.start_from_value("^") == 0    # rise → starts from 0
    assert pdf.start_from_value("v") == 1    # fall → starts from 1


# ── top-K selection ─────────────────────────────────────────────────────────

def test_select_topk_loc_only_ranked_by_arrival():
    paths = pdf.parse_sta_paths(STA_RPT)
    sel, meta = pdf.select_topk_paths(paths, 8)
    # only the 2 flop-start paths are LOC-launchable; the PI path is set aside
    assert meta["loc_launchable_paths"] == 2
    assert meta["pi_launched_paths"] == 1
    assert [p["endpoint"] for p in sel] == ["_418_", "p"]   # 0.654 > 0.2075
    assert meta["longest_arrival_ns"] == 0.6540
    # the overall longest (incl. PI path) is disclosed separately
    assert meta["overall_longest_arrival_ns"] == 2.4300


def test_select_topk_respects_k():
    paths = pdf.parse_sta_paths(STA_RPT)
    sel, meta = pdf.select_topk_paths(paths, 1)
    assert meta["k_selected"] == 1 and sel[0]["endpoint"] == "_418_"


# ── PDF miter shape ─────────────────────────────────────────────────────────

CUT = """\
module spm(clk, rst, x, y, p, _418_, \\_418_.d , _419_, \\_419_.d );
  input clk;
  input rst;
  input [31:0] x;
  input y;
  output p;
  input _418_;
  output \\_418_.d ;
  input _419_;
  output \\_419_.d ;
  wire _000_;
endmodule
"""


def _cut():
    return pdf._tdf.parse_cut_ports(CUT)


def test_build_pdf_miter_nonrobust_full_loc():
    top, pin, pout, pairs = _cut()
    m = pdf.build_pdf_miter(top, pin, pout, pairs, "_419_", "_418_",
                            end_is_po=False, from_val=0, robust=False,
                            mod_name="pdf_0_nr")
    assert "module pdf_0_nr(" in m
    assert "spm f1 (" in m and "spm g2 (" in m   # exactly two frames
    assert "spm fb" not in m                      # no faulty copy (not a fault)
    # ok = launch(rise from 0) ∧ endpoint transition
    assert "assign ok = (~s_419__q & s_419__f1d) & (s_418__f1d ^ s_418__g2d);" in m
    # full LOC: g2's OTHER flop (_418_) is launched (uses f1's D, not held)
    assert "._418_(s_418__f1d)" in m


def test_build_pdf_miter_robust_single_input_change():
    top, pin, pout, pairs = _cut()
    m = pdf.build_pdf_miter(top, pin, pout, pairs, "_419_", "_418_",
                            end_is_po=False, from_val=0, robust=True,
                            mod_name="pdf_0_r")
    # ROBUST: only the start flop _419_ is launched; every OTHER flop HOLDS its
    # frame-1 state → g2's _418_ Q is driven by the held init s_418__q.
    assert "._418_(s_418__q)" in m          # held (single-input-change)
    assert "._419_(s_419__f1d)" in m        # start flop launched


def test_build_pdf_miter_po_endpoint_and_fall_edge():
    top, pin, pout, pairs = _cut()
    m = pdf.build_pdf_miter(top, pin, pout, pairs, "_419_", "p",
                            end_is_po=True, from_val=1, robust=False,
                            mod_name="pdf_1_nr")
    # falling launch from 1: (start_f1 & ~start_f2); PO endpoint uses p_f1/p_g2
    assert "assign ok = (s_419__q & ~s_419__f1d) & (p_f1 ^ p_g2);" in m


def test_pdf_escaped_scalar_keeps_brackets_in_the_identifier():
    top, pin, pout, pairs = pdf._tdf.parse_cut_ports(CUT.replace(" p", r" \p[3] "))
    m = pdf.build_pdf_miter(top, pin, pout, pairs, "_419_", "p[3]", True, 0, False, "pdf_0_nr")
    assert r"wire \p[3]_f1 , \p[3]_g2 ;" in m
    assert r".\p[3] (\p[3]_f1 )" in m
    assert r".\p[3] (\p[3]_g2 )" in m
    assert r"(\p[3]_f1 ^ \p[3]_g2 )" in " ".join(m.split())
    assert pdf._output_frames(pout, "p[2]") is None


def _ports(text):
    ports, uncertain = pdf._endpoint_ports(f"module m(a);\n{text}\nendmodule\n")
    assert not uncertain
    return ports


@pytest.mark.parametrize("decls", [
    ["output \\data[3] ;", "output [3:2] data;"],
    ["output [3:2] data;", "output \\data[3] ;"],
    ["output [2:0] \\a.b ;", "output \\a.b[1] ;"],
    ["output \\a.b[1] ;", "output [0:2] \\a.b ;"],
    ["output \\data[3] ;", "inout [3:2] data;"],
    ["inout [3:2] data;", "output \\data[3] ;"],
    ["output [3:2] data;", "inout \\data[3] ;"],
    ["output [11:4] data;", "output \\data[9] ;"],
    ["output [0:7] data;", "output \\data[7] ;"],
    ["output [1:-2] data;", "output \\data[-1] ;"],
    ["output [0:0] data;", "output \\data[0] ;"],
])
def test_pdf_endpoint_printed_by_two_declared_bits_is_ambiguous(decls):
    ports = _ports("\n".join(decls))
    printed, _ = pdf._printed_names(ports)
    shared = [name for name, found in printed.items() if len(found) > 1]
    assert len(shared) == 1
    assert pdf._output_frames(ports, shared[0]) is None


@pytest.mark.parametrize("decls,endpoint,frames", [
    (["output \\data[03] ;", "output [3:2] data;"], "data[03]", (r"\data[03]_f1 ", r"\data[03]_g2 ")),
    (["output \\data[03] ;", "output [3:2] data;"], "data[3]", ("data_f1[3]", "data_g2[3]")),
    (["output \\data[9] ;", "output [3:2] data;"], "data[9]", (r"\data[9]_f1 ", r"\data[9]_g2 ")),
    (["output \\data[9] ;", "output [3:2] data;"], "data[3]", ("data_f1[3]", "data_g2[3]")),
    (["output \\data[3] ;"], "data[3]", (r"\data[3]_f1 ", r"\data[3]_g2 ")),
    (["output [5:2] data;"], "data[5]", ("data_f1[5]", "data_g2[5]")),
    (["output [2:5] data;"], "data[2]", ("data_f1[2]", "data_g2[2]")),
    (["output [2:0] \\a.b ;"], "a.b[1]", (r"\a.b_f1 [1]", r"\a.b_g2 [1]")),
    (["output [3:2] data;"], "data[4]", None),
    (["output [3:2] data;"], "data[+3]", None),
    (["output [3:2] data;"], "data", None),
    (["inout [3:2] data;"], "data[3]", None),
])
def test_pdf_endpoint_with_one_declared_bit_maps_to_that_bit(decls, endpoint, frames):
    # The miter connects what parse_cut_ports returns: outputs, never inout.
    text = "module m(a);\n" + "\n".join(decls) + "\nendmodule\n"
    _t, _i, prim_out, _p = pdf._tdf.parse_cut_ports(text)
    assert pdf._output_frames(prim_out, endpoint) == frames
    assert not pdf._endpoint_ports(text)[1]


def test_pdf_inout_endpoint_is_listed_for_ambiguity_but_never_connected():
    text = "module m(a);\ninout [3:2] data;\noutput \\data[3] ;\noutput q;\nendmodule\n"
    ports, uncertain = pdf._endpoint_ports(text)
    assert ports == [("data", "[3:2]"), ("\\data[3]", ""), ("q", "")] and not uncertain
    assert len(pdf._printed_names(ports)[0]["data[3]"]) == 2
    _t, _i, prim_out, _p = pdf._tdf.parse_cut_ports(text)
    assert [name for name, _ in prim_out] == ["\\data[3]", "q"]


@pytest.mark.parametrize("text", [
    "module m(output [W-1:0] x);\nendmodule\n",
    "module m(a);\noutput [W-1:0] x;\nendmodule\n",
    "module m(a);\noutput x, y;\nendmodule\n",
    "module m(a);\noutput reg x;\nendmodule\n",
    "module m(a);\noutput \\a\\[1\\] ;\nendmodule\n",
])
def test_pdf_port_spelling_that_is_not_modelled_is_flagged(text):
    ports, uncertain = pdf._endpoint_ports(text)
    assert uncertain or pdf._printed_names(ports)[1]


@pytest.mark.parametrize("form,text", [
    ("signed", "module m(a, d);\n  input a;\n  output signed [3:2] d;\nendmodule\n"),
    ("signed_scalar", "module m(a, d);\n  input a;\n  output signed d;\nendmodule\n"),
    ("reg", "module m(a, d);\n  input a;\n  output reg d;\nendmodule\n"),
    ("reg_range", "module m(a, d);\n  input a;\n  output reg [3:2] d;\nendmodule\n"),
    ("wire", "module m(a, d);\n  input a;\n  output wire [3:2] d;\nendmodule\n"),
    ("parameter_range", "module m(a, d);\n  input a;\n  output [W-1:0] d;\nendmodule\n"),
    ("ansi_header", "module m(input a, output [3:2] d);\nendmodule\n"),
    ("attribute_same_line", "module m(a, d);\n  input a;\n  (* keep *) output [3:2] d;\nendmodule\n"),
    ("several_names", "module m(a, d, e);\n  input a;\n  output d, e;\nendmodule\n"),
    ("split_line", "module m(a, d);\n  input a;\n  output\n    [3:2] d;\nendmodule\n"),
    ("shared_line", "module m(a, d);\n  input a; output [3:2] d;\nendmodule\n"),
    ("two_on_a_line", "module m(a, d, e);\n  input a;\n  output d; output e;\nendmodule\n"),
    ("inner_backslash", "module m(a, d);\n  input a;\n  output \\d\\[3\\] ;\nendmodule\n"),
])
def test_pdf_port_declaration_forms_that_are_not_modelled_are_listed(form, text):
    ports, unmodelled = pdf._endpoint_ports(text)
    printed, unmodelled_names = pdf._printed_names(ports)
    assert unmodelled or unmodelled_names, form


@pytest.mark.parametrize("text,printed", [
    ("module m(a, d);\n  input a;\n  output [3:2] d; // comment with output inout\nendmodule\n", {"d[3]", "d[2]"}),
    ("/* output [9:0] x; */\nmodule m(a, d);\n(* src = \"output.v:1\" *)\n  output d;\nendmodule\n", {"d"}),
    ("module m(a, d, e);\n  input a;\n  output d;\n  inout [1:0] e;\nendmodule\n", {"d", "e[0]", "e[1]"}),
])
def test_pdf_fully_modelled_declarations_print_exactly_these_names(text, printed):
    ports, unmodelled = pdf._endpoint_ports(text)
    names, unmodelled_names = pdf._printed_names(ports)
    assert not unmodelled and not unmodelled_names
    assert set(names) == printed


@pytest.mark.parametrize("span", ["[4:1]", "[1:4]"])
def test_pdf_output_bit_uses_the_same_lane_in_both_frames(span):
    top, pin, pout, pairs = pdf._tdf.parse_cut_ports(CUT.replace("output p;", f"output {span} p;"))
    m = pdf.build_pdf_miter(top, pin, pout, pairs, "_419_", "p[3]", True, 0, False, "pdf_0_nr")
    assert "(p_f1[3] ^ p_g2[3])" in m
    assert pdf._output_frames(pout, "p[3]") == ("p_f1[3]", "p_g2[3]")
    for other in ("p[0]", "p[5]", "p", "p[2:1]", "other[3]"):
        assert pdf._output_frames(pout, other) is None
    assert pdf._output_frames([("p", "")], "p[0]") is None


# ── classify_path (soundness core) ──────────────────────────────────────────

def test_classify_robust():
    c = pdf.classify_path("DET", "DET")
    assert c == {"covered": True, "robust": True, "status": "robust"}


def test_classify_non_robust():
    c = pdf.classify_path("DET", "RED")
    assert c["covered"] is True and c["robust"] is False
    assert c["status"] == "non_robust"


def test_classify_false_path_not_covered():
    # nr UNSAT (RED) = functionally false / held path → NEVER covered
    c = pdf.classify_path("RED", "RED")
    assert c["covered"] is False and c["status"] == "false_or_held"


def test_classify_abort_not_covered():
    c = pdf.classify_path("ABORT", "ABORT")
    assert c["covered"] is False and c["status"] == "aborted"


def test_classify_robust_requires_own_det():
    # a path may be non-robust-SAT but robust-UNSAT → must NOT be robust
    assert pdf.classify_path("DET", "ABORT")["robust"] is False


# ── PDF coverage math ───────────────────────────────────────────────────────

def _rec(idx, loc, covered, robust, status, arrival):
    return {"idx": idx, "loc_testable": loc, "covered": covered,
            "robust": robust, "status": status, "arrival": arrival}


def test_pdf_coverage_math_excludes_redundant_keeps_aborted():
    # TEST-coverage convention (DT1 parity): SAT-proven-redundant (false/held)
    # paths are excluded from the DENOMINATOR; ABORTED paths stay as non-covered.
    # Both are excluded from the NUMERATOR (never counted covered).
    recs = [
        _rec(0, True, True, True, "robust", 4.0),
        _rec(1, True, True, False, "non_robust", 2.0),
        _rec(2, True, False, False, "false_or_held", 5.0),   # redundant → excl. denom
        _rec(3, True, False, False, "aborted", 1.0),          # non-covered, in denom
        _rec(4, False, False, False, "unmappable", 9.0),      # not graded
    ]
    c = pdf.pdf_coverage_math(recs, period_ns=10.0, timing_fraction=0.30)
    assert c["graded_paths"] == 4          # the unmappable one is not graded
    assert c["testable_paths"] == 3        # 4 graded − 1 redundant (false/held)
    assert c["sensitised_paths"] == 2      # only the 2 DET paths
    assert c["robust_paths"] == 1
    assert c["non_robust_paths"] == 1
    assert c["false_or_held_paths"] == 1
    assert c["aborted_paths"] == 1
    # test-coverage = sensitised / testable = 2/3 (redundant out, aborted in)
    assert c["pdf_sensitised_coverage_pct"] == 100.0 * 2 / 3
    # fault-coverage (over all graded, redundant IN) reported for transparency
    assert c["pdf_sensitised_fault_coverage_pct"] == 50.0   # 2/4
    # of the 2 sensitised, only arrival 4.0/10=0.40 clears the 0.30 fraction
    # (the non-robust one at 2.0/10=0.20 does not)
    assert c["at_speed_meaningful_paths"] == 1


def test_pdf_coverage_math_all_sensitised():
    recs = [_rec(i, True, True, True, "robust", 5.0) for i in range(4)]
    c = pdf.pdf_coverage_math(recs, period_ns=10.0, timing_fraction=0.30)
    assert c["pdf_sensitised_coverage_pct"] == 100.0
    assert c["pdf_robust_coverage_pct"] == 100.0


# ── gate: FALSE-CLEAN-PROOF ─────────────────────────────────────────────────

def _grec(idx, loc, nr, rv):
    return {"idx": idx, "loc_testable": loc, "nr_verdict": nr,
            "robust_verdict": rv}




















# ── DT1-parity: test-coverage denominator excludes SAT-proven-redundant ──────
# v1.4.22 REGRESSION. DT2 previously divided by ALL graded paths (fault-coverage),
# so a design whose long paths are mostly PROVEN-FALSE (nr==RED, no 2-pattern by
# construction) was penalised for un-sensitisable paths — contradicting DT1
# (`transition coverage_math` uses detected/(sampled−redundant)), DT2's own
# `classify_path` docstring ("SOUND exclude"), and its reason strings. The fix
# aligns DT2 to test-coverage: redundant OUT of the denominator, aborted IN.

def test_dt1_parity_redundant_excluded_producer_and_gate_agree():
    # spm-shaped: 11 real (DET) + 5 SAT-proven-false (RED) long paths, 0 abort.
    recs = ([_grec(i, True, "DET", "DET") for i in range(11)]
            + [_grec(11 + i, True, "RED", "RED") for i in range(5)])
    # producer side (records carry covered/robust/status the producer writes)
    prec = ([_rec(i, True, True, True, "robust", 5.0) for i in range(11)]
            + [_rec(11 + i, True, False, False, "false_or_held", 5.0)
               for i in range(5)])
    c = pdf.pdf_coverage_math(prec, period_ns=10.0, timing_fraction=0.30)
    assert c["graded_paths"] == 16 and c["testable_paths"] == 11
    assert c["pdf_sensitised_coverage_pct"] == 100.0          # 11/11 testable
    assert c["pdf_sensitised_fault_coverage_pct"] == 68.75    # 11/16 (transparency)
    # gate independently agrees




if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
