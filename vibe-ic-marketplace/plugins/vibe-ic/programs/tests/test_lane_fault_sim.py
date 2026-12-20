"""The lane fault simulator gives the records Icarus gives, or steps aside and says why."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import lane_fault_sim  # noqa: E402
import production_test_fault_grade as grader  # noqa: E402
from lane_fault_sim_net import Unsupported, read_vvp  # noqa: E402
from test_production_test_fault_grade import PAR_CONTROLS, PAR_LOGIC, PAR_NETLIST, _par_program  # noqa: E402

# The scan cell the way real cell libraries model it: gates around a sequential UDP.
UDP_MODELS = """`timescale 1ns/1ps
primitive lane_dff (q, d, clk);
  output q; reg q; input d, clk;
  table
    0 r : ? : 0;
    1 r : ? : 1;
    ? f : ? : -;
    * ? : ? : -;
  endtable
endprimitive
module SDFF (input D, input SI, input SE, input CLK, output Q);
  wire nse, a0, a1, m;
  not (nse, SE); and (a0, D, nse); and (a1, SI, SE); or (m, a0, a1);
  lane_dff u (Q, m, CLK);
endmodule
module AND2 (input A1, input A2, output Z); and (Z, A1, A2); endmodule
module BUF (input I, output Z); buf (Z, I); endmodule
"""


def _tools():
    if not (shutil.which("iverilog") and shutil.which("vvp") and (shutil.which("gcc") or shutil.which("cc"))):
        pytest.skip("Icarus and a C compiler are in the EDA image, not on this host")


@pytest.mark.parametrize("model", ["stuck_at", "transition"])
@pytest.mark.parametrize("parallel", [False, True])
def test_the_lane_engine_grades_exactly_what_icarus_grades(tmp_path, monkeypatch, model, parallel):
    _tools()
    (tmp_path / "cells.v").write_text(UDP_MODELS)
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))

    def grade(name):
        return grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "chip.json",
                            tmp_path / name, jobs=4, logic=PAR_LOGIC, model=model,
                            parallel_scan={"controls": PAR_CONTROLS, "shift_value": 1} if parallel else None)

    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    icarus = grade("icarus")
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    lanes = grade("lanes")
    assert icarus["lane_fault_sim"] == {"used": False, "why": "turned off by VIBEIC_LANE_FAULT_SIM=0"}
    assert lanes["lane_fault_sim"]["used"], lanes["lane_fault_sim"]
    assert all(check["identical"] for check in lanes["lane_fault_sim"]["native_cross_check"])
    assert icarus["status"] == lanes["status"] == "PASS", (icarus.get("detail"), lanes.get("detail"))
    assert icarus["fault_simulation"]["mode"] == lanes["fault_simulation"]["mode"] == (
        "parallel_scan_load" if parallel else "serial"), icarus["fault_simulation"]
    for key in ("classes", "detected", "possibly_detected", "undetected", "first_detection_time_ps",
                "state_dependent", "fault_coverage_pct"):
        assert icarus[key] == lanes[key], key
    assert icarus["detected"] > 0
    if model == "stuck_at":
        # several faults share one process: every lane's start state was checked
        assert lanes["lane_fault_sim"]["start_state_check"]["differ"] == 0


def test_a_behavioural_flop_hands_the_grade_back_to_icarus(tmp_path):
    _tools()
    (tmp_path / "cells.v").write_text(UDP_MODELS.replace(
        "lane_dff u (Q, m, CLK);", "reg r; always @(posedge CLK) r <= m; assign Q = r;"))
    (tmp_path / "chip.v").write_text(PAR_NETLIST)
    (tmp_path / "chip.json").write_text(json.dumps(_par_program()))
    report = grader.grade(tmp_path / "chip.v", "chip", [tmp_path / "cells.v"], tmp_path / "chip.json",
                          tmp_path / "w", jobs=2, logic=PAR_LOGIC)
    assert report["status"] == "PASS"
    assert not report["lane_fault_sim"]["used"]
    assert report["lane_fault_sim"]["why"]          # the reason is named, e.g. a thread that writes the design


def test_unsupported_netlist_constructs_are_named(tmp_path):
    vvp = tmp_path / "x.vvp"
    vvp.write_text(':vpi_time_precision - 12;\nS_0x1 .scope module, "top" "top" 2 3, 0 0 0;\n'
                   'L_0x2 .functor XOR 1, C4<0>, C4<1>, C4<0>, C4<0>;\n')
    with pytest.raises(Unsupported, match="functor type XOR"):
        read_vvp(vvp)
    vvp.write_text(':vpi_time_precision - 12;\nS_0x1 .scope module, "top" "top" 2 3, 0 0 0;\n'
                   'L_0x2 .functor AND 1 [6 2], C4<0>, C4<1>, C4<0>, C4<0>;\n')
    with pytest.raises(Unsupported, match="drive strength"):
        read_vvp(vvp)


def test_a_bench_that_is_not_the_generated_template_is_refused(tmp_path):
    bench = tmp_path / "production_fault_grade_tb.v"
    body = ["`timescale 1ns/1ps", "module production_fault_grade_tb;", "reg a;", "wire y;",
            "chip dut(.a(a),.y(y));", "reg [51:0] events [0:3];", "reg [63:0] waits [0:3];",
            "integer checks=0, errors=0, row, fault, fault_first, fault_last, hit_hard, hit_soft, quiet=0,",
            "  state, hard0, hard1, soft_any, first, last;", "task check(input actual, input expected, input integer at, input integer pin);",
            "begin if (!quiet) begin checks=checks+1;", "$display(\"extra\");"]
    bench.write_text("\n".join(body) + "\n")
    with pytest.raises(Unsupported, match="differs from the template"):
        lane_fault_sim.read_bench(bench, "S", {})


def test_the_switch_and_caller_reasons_keep_icarus(tmp_path, monkeypatch):
    report = {}
    monkeypatch.setenv("VIBEIC_LANE_FAULT_SIM", "0")
    assert lane_fault_sim.span_results({"binary": tmp_path / "grade.vvp", "prefix": "vvp"}, [(0, 1)], jobs=1,
                                       report=report, native=None) is None
    assert report["lane_fault_sim"]["why"] == "turned off by VIBEIC_LANE_FAULT_SIM=0"
    monkeypatch.delenv("VIBEIC_LANE_FAULT_SIM")
    assert lane_fault_sim.span_results({"binary": tmp_path / "grade.vvp", "prefix": "vvp"}, [(0, 1)], jobs=1,
                                       report=report, native=None, refuse="SDF delays") is None
    assert report["lane_fault_sim"] == {"used": False, "why": "SDF delays"}
