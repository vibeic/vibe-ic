"""Independent review (SDD parallel scan load): the parallel bench never detects what the serial program does not,
including faults on the scan-enable tree and the scan clock tree; the chain tracer never crosses a mux."""
import pytest

import production_test_fault_grade as grader
from test_production_test_fault_grade import PAR_CONTROLS, PAR_LOGIC, PAR_NETLIST, _grade_par

# a buffered scan-enable tree and a buffered scan clock: faults there act on shift AND capture
TREES = (PAR_NETLIST
         .replace("SDFF s0 (.D(a), .SI(si), .SE(se), .CLK(clk), .Q(q0));",
                  "BUF be (.I(se), .Z(se_b));\n  BUF bc (.I(clk), .Z(clk_b));\n"
                  "  SDFF s0 (.D(a), .SI(si), .SE(se_b), .CLK(clk_b), .Q(q0));")
         .replace("SDFF s1 (.D(d1), .SI(q0), .SE(se), .CLK(clk), .Q(so));",
                  "SDFF s1 (.D(d1), .SI(q0), .SE(se_b), .CLK(clk_b), .Q(so));"))


def test_parallel_detects_a_subset_with_enable_and_clock_trees(tmp_path):
    serial = _grade_par(tmp_path, "serial_t", TREES, False)
    parallel = _grade_par(tmp_path, "parallel_t", TREES, True)
    assert serial["status"] == parallel["status"] == "PASS"
    assert parallel["fault_simulation"]["mode"] == "parallel_scan_load", parallel["fault_simulation"]
    extra = set(parallel["classes"]["detected"]) - set(serial["classes"]["detected"])
    assert not extra, extra


def test_the_tracer_refuses_a_mux_on_the_chain():
    muxed = PAR_NETLIST.replace("SDFF s1 (.D(d1), .SI(q0)",
                                "MUX2 m0 (.A0(q0), .A1(a), .S(se), .Z(qm));\n  SDFF s1 (.D(d1), .SI(qm)")
    logic = {**PAR_LOGIC, "MUX2": {"outputs": {"Z"}, "reads": {"Z": {"A0", "A1", "S"}}}}
    with pytest.raises(ValueError):
        grader.scan_chain_nets(muxed, "chip", logic, "si", "so", ["s0", "s1"])


def test_the_tracer_refuses_a_cell_whose_liberty_names_a_second_input():
    gated = PAR_NETLIST.replace("SDFF s1 (.D(d1), .SI(q0)",
                                "AND2 g1 (.A1(q0), .A2(se), .Z(qg));\n  SDFF s1 (.D(d1), .SI(qg)")
    logic = {**PAR_LOGIC, "AND2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "buffer_outputs": {}}}
    with pytest.raises(ValueError):
        grader.scan_chain_nets(gated, "chip", logic, "si", "so", ["s0", "s1"])
