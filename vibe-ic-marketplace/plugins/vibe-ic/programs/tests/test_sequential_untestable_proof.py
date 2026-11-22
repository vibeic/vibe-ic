"""Sequential untestability proof of stuck-at faults for a no-scan test set.

A fault is excluded from the coverage denominator only when the model checker
completes a proof; a detected control fault must come back testable, or no
proof of the run is used.
"""
import json
import shutil
from pathlib import Path

import pytest

import sequential_untestable_proof as prover

LIB = r"""library (mini) {
  cell (INV) { pin (A) { direction : input; } pin (Y) { direction : output; function : "!A"; } }
  cell (AND2) { pin (A) { direction : input; } pin (B) { direction : input; }
                pin (Y) { direction : output; function : "(A&B)"; } }
  cell (OR2) { pin (A) { direction : input; } pin (B) { direction : input; }
               pin (Y) { direction : output; function : "(A|B)"; } }
  cell (DFFR) {
    ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; clear : "!RN"; }
    pin (D) { direction : input; } pin (CLK) { direction : input; clock : true; }
    pin (RN) { direction : input; } pin (Q) { direction : output; function : "IQ"; }
  }
}
"""

# q0 <= d, q1 <= q0 & en, y = q1 & q0. The reset pin of q1 is redundant: while reset is held
# y is 0 through q0, and after one reset clock q1's D (q0 & en) is 0 because q0 was reset.
NETLIST = """module top (clk, rst_n, d, en, y);
 input clk;
 input rst_n;
 input d;
 input en;
 output y;
 wire q0, q1, a;
 DFFR r0 (.D(d), .CLK(clk), .RN(rst_n), .Q(q0));
 AND2 g0 (.A(q0), .B(en), .Y(a));
 DFFR r1 (.D(a), .CLK(clk), .RN(rst_n), .Q(q1));
 AND2 g1 (.A(q1), .B(q0), .Y(y));
endmodule
"""


def _program(tmp_path, reset_value):
    events = lambda *pairs: [{"event": e, "time": f"{t}ps"} for e, t in pairs]
    program = {"signals": [{"name": json.dumps(n), "role": r} for n, r in
                           (("clk", "In"), ("rst_n", "In"), ("d", "In"), ("en", "In"), ("y", "Out"))],
               "cycles": [{"period": "1000ps", "pins": [
                   {"name": '"clk"', "events": events(("D", 0), ("U", 500))},
                   {"name": '"rst_n"', "events": events(("U" if reset_value else "D", 0))},
                   {"name": '"d"', "events": events(("D", 0))},
                   {"name": '"en"', "events": events(("D", 0))}]}]}
    path = tmp_path / "program.json"
    path.write_text(json.dumps(program))
    return path


def test_the_first_cycle_values_come_from_the_test_set(tmp_path):
    program = json.loads(_program(tmp_path, 0).read_text())
    assert prover.first_edge_values(program, "clk", ["rst_n"]) == {"rst_n": 0}
    program["cycles"][0]["pins"][1]["events"] = []
    with pytest.raises(ValueError):
        prover.first_edge_values(program, "clk", ["rst_n"])


def test_a_pin_fault_is_injected_on_that_pin_only_and_a_stem_fault_on_the_net():
    branch = prover._inject(NETLIST, "top", "r1.RN sa1", {"DFFR": {"Q"}, "AND2": {"Y"}})
    assert ".RN(1'b1)" in branch and branch.count("RN(rst_n)") == 1 and "module top__faulty" in branch
    stem = prover._inject(NETLIST, "top", "g0.Y sa0", {"DFFR": {"Q"}, "AND2": {"Y"}})
    assert ".Y(__fault_stem_dangling)" in stem and "assign a = 1'b0;" in stem
    assert prover._inject(NETLIST, "top", "y sa1", {}) is None


def test_a_port_fault_is_applied_in_the_miter_and_reset_is_held_only_in_the_first_cycle():
    text = prover.miter_source("top", [("clk", ""), ("rst_n", ""), ("d", ""), ("en", "")], [("y", "")],
                               {"rst_n": 0}, "y sa1", "clk")
    assert "(first ? 1'b0 : rst_n)" in text and "|(y_g ^ 1'b1)" in text and "top__faulty" not in text
    bus = prover.miter_source("top", [("clk", "")], [("o", "[3:0]")], {}, "o[2] sa0", "clk")
    assert "((o_f & ~4'd4) | 4'd0)" in bus


def test_controls_are_the_earliest_detected_cell_pin_faults():
    report = {"classes": {"detected": ["a.Y sa1", "b.A sa0", "y sa1", "c.Y sa0"]},
              "first_detection_time_ps": {"a.Y sa1": 30, "b.A sa0": 10, "y sa1": 1, "c.Y sa0": 50}}
    assert prover.controls(report) == ["b.A sa0", "a.Y sa1"]


needs_tools = pytest.mark.skipif(not (shutil.which("yosys") and shutil.which("yosys-abc")),
                                 reason="needs yosys and yosys-abc")


@needs_tools
def test_a_redundant_reset_pin_is_proven_and_detectable_faults_are_not(tmp_path):
    (tmp_path / "mini.lib").write_text(LIB)
    (tmp_path / "top.v").write_text(NETLIST)
    report = prover.run(tmp_path / "top.v", "top", [str(tmp_path / "mini.lib")], _program(tmp_path, 0), "clk",
                        ["r1.RN sa1", "r0.D sa0", "g0.B sa1"], ["g1.Y sa1", "y sa0"], tmp_path / "w")
    assert report["status"] == "PASS", report
    assert [c["verdict"] for c in report["controls"]] == ["testable", "testable"]
    assert report["untestable"] == ["r1.RN sa1"]
    assert sorted(report["testable"]) == ["g0.B sa1", "r0.D sa0"]


@needs_tools
def test_no_proof_is_used_when_a_control_does_not_come_back_testable(tmp_path):
    (tmp_path / "mini.lib").write_text(LIB)
    (tmp_path / "top.v").write_text(NETLIST)
    report = prover.run(tmp_path / "top.v", "top", [str(tmp_path / "mini.lib")], _program(tmp_path, 0), "clk",
                        ["r1.RN sa1"], ["r1.RN sa1"], tmp_path / "w")
    assert report["status"] == "NOT_MEASURED" and report["untestable"] == []


@needs_tools
def test_a_test_set_that_starts_without_reset_proves_nothing_about_reset_pins(tmp_path):
    (tmp_path / "mini.lib").write_text(LIB)
    (tmp_path / "top.v").write_text(NETLIST)
    report = prover.run(tmp_path / "top.v", "top", [str(tmp_path / "mini.lib")], _program(tmp_path, 1), "clk",
                        ["r1.RN sa1"], ["g1.Y sa1"], tmp_path / "w")
    assert "r1.RN sa1" not in report["untestable"]


# The second output z (declared on the same line as y, which the netlist text reader does not
# see) is the only place g2's fault shows. A miter comparing y alone would "prove" g2.Y sa0.
HIDDEN = NETLIST.replace(" output y;", " output y; output z;").replace(
    " AND2 g1 (.A(q1), .B(q0), .Y(y));", " AND2 g1 (.A(q1), .B(q0), .Y(y));\n AND2 g2 (.A(d), .B(d), .Y(z));").replace(
    "module top (clk, rst_n, d, en, y);", "module top (clk, rst_n, d, en, y, z);")


@needs_tools
def test_an_output_the_text_reader_misses_refuses_the_run(tmp_path):
    import production_test_fault_grade as grader
    assert "z" not in [p["name"] for p in grader.top_ports(HIDDEN, "top")[0]]
    (tmp_path / "mini.lib").write_text(LIB)
    (tmp_path / "top.v").write_text(HIDDEN)
    report = prover.run(tmp_path / "top.v", "top", [str(tmp_path / "mini.lib")], _program(tmp_path, 0), "clk",
                        ["g2.Y sa0", "r1.RN sa1"], ["g1.Y sa1", "y sa0"], tmp_path / "w")
    assert report["status"] == "NOT_MEASURED" and "g2.Y sa0" not in report["untestable"]
    assert report["untestable"] == []
