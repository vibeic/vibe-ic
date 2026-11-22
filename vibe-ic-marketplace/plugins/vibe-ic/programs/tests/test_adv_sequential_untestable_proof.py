"""Adversarial review tests for sequential_untestable_proof (independent reviewer)."""
import json
import shutil
import subprocess

import pytest

import sequential_untestable_proof as prover
from test_sequential_untestable_proof import LIB, _program

needs_tools = pytest.mark.skipif(not (shutil.which("yosys") and shutil.which("yosys-abc")),
                                 reason="needs yosys and yosys-abc")

LIB_T = LIB.rstrip().rstrip("}") + """
  cell (TBUF) { pin (A) { direction : input; } pin (E) { direction : input; }
                pin (Y) { direction : output; function : "A"; three_state : "!E"; } }
}
"""

# q0 <= d (reset 0); y = q0; z = 1'b0 | q0 through an OR. Every fault below is guaranteed-detectable.
SIMPLE = """module top (clk, rst_n, d, en, y);
 input clk;
 input rst_n;
 input d;
 input en;
 output y;
 wire q0;
 DFFR r0 (.D(d), .CLK(clk), .RN(rst_n), .Q(q0));
 AND2 g (.A(q0), .B(q0), .Y(y));
endmodule
"""

TRI = """module top (clk, rst_n, d, en, y);
 input clk;
 input rst_n;
 input d;
 input en;
 output y;
 wire q0;
 DFFR r0 (.D(d), .CLK(clk), .RN(rst_n), .Q(q0));
 TBUF t (.A(q0), .E(en), .Y(y));
endmodule
"""

TWO = """module top (clk, rst_n, d, en, y, z);
 input clk;
 input rst_n;
 input d;
 input en;
 output y;
 output z;
 wire q0, q1, a;
 DFFR r0 (.D(d), .CLK(clk), .RN(rst_n), .Q(q0));
 AND2 g0 (.A(q0), .B(en), .Y(a));
 DFFR r1 (.D(a), .CLK(clk), .RN(rst_n), .Q(q1));
 AND2 g1 (.A(q1), .B(q0), .Y(y));
 OR2 g2 (.A(q1), .B(q0), .Y(z));
endmodule
"""


def _run(tmp_path, netlist, faults, controls, lib=LIB):
    (tmp_path / "mini.lib").write_text(lib)
    (tmp_path / "top.v").write_text(netlist)
    return prover.run(tmp_path / "top.v", "top", [str(tmp_path / "mini.lib")], _program(tmp_path, 0), "clk",
                      faults, controls, tmp_path / "w")


@needs_tools
@pytest.mark.parametrize("fault", ["r0.CLK sa0", "r0.CLK sa1", "clk sa0", "clk sa1"])
def test_a_stuck_clock_is_never_proven_untestable(tmp_path, fault):
    # Good q0 follows d after reset; a frozen faulty q0 is reset to 0 and stays: d=1 detects it.
    report = _run(tmp_path, SIMPLE, [fault], ["g.Y sa1", "g.A sa0"])
    assert fault not in report["untestable"], report


@needs_tools
def test_a_reset_pin_detectable_by_a_later_reset_is_not_proven(tmp_path):
    # Load q0=1 with d, then assert reset: good y=0 at once, faulty (RN sa1) stays 1.
    report = _run(tmp_path, SIMPLE, ["r0.RN sa1"], ["g.Y sa1", "g.A sa0"])
    assert "r0.RN sa1" not in report["untestable"], report


@needs_tools
@pytest.mark.parametrize("fault", ["t.E sa0", "t.E sa1", "t.A sa0", "r0.D sa1"])
def test_tristate_enable_and_data_faults_are_not_proven(tmp_path, fault):
    report = _run(tmp_path, TRI, [fault], ["r0.D sa0", "t.A sa1"], lib=LIB_T)
    assert fault not in report["untestable"], report


@needs_tools
def test_controls_must_guard_the_stage_that_proves(tmp_path, monkeypatch):
    # A broken unbounded stage that answers "equivalent" for everything. The two earliest-detected
    # controls are settled by the first-cycle BMC, so they never reach the stage that proves.
    real = subprocess.run

    def fake(cmd, *a, **k):
        if any("dprove" in str(part) for part in cmd):
            return subprocess.CompletedProcess(cmd, 0, "Networks are equivalent.  Time = 0.0 sec\n", "")
        return real(cmd, *a, **k)

    monkeypatch.setattr(prover.subprocess, "run", fake)
    report = _run(tmp_path, TWO, ["r0.D sa0"], ["g1.Y sa1", "g2.Y sa1"])
    engines = [c.get("engine") for c in report.get("controls") or report.get("results") or []]
    assert not (report["status"] == "PASS" and "r0.D sa0" in report["untestable"]), (engines, report)
