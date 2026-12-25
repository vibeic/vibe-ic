"""Native control qualification distinguishes rejection from an unmeasured run."""
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
SPEC = importlib.util.spec_from_file_location("control_result_scorer", SCRIPT)
S = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(S)
PASS = re.compile("CHECK_OK")
FAIL = re.compile("CHECK_BAD")


@pytest.mark.parametrize("rc", [0, 1, 2, 123, 124, 125, 126, 127, 128, 137, 255, -9])
def test_icarus_explicit_failure_exit_convention(rc):
    expected = False if 0 <= rc <= 123 else None
    assert S._control_marker_result("CHECK_BAD", rc, PASS, FAIL, "iverilog") is expected


@pytest.mark.parametrize("simulator", ["iverilog", "verilator"])
def test_clean_marker_protocol_retains_failure_veto(simulator):
    assert S._control_marker_result("CHECK_OK", 0, PASS, FAIL, simulator) is True
    assert S._control_marker_result("CHECK_OK\nCHECK_BAD", 0, PASS, FAIL, simulator) is False
    assert S._control_marker_result("no match", 0, PASS, FAIL, simulator) is False
    assert S._control_marker_result("no match", 0, PASS, None, simulator) is False
    assert S._control_marker_result("CHECK_OK", 1, PASS, FAIL, simulator) is None
    assert S._control_marker_result("CHECK_BAD\nTIMEOUT", 0, PASS, FAIL, simulator) is None
    assert S._control_marker_result("", 1, PASS, FAIL, simulator) is None


TB = """module tb;
  reg toggle = 0;
  integer code;
  initial begin
    if ($test$plusargs("both")) begin
      $display("CHECK_OK"); $display("CHECK_BAD"); $finish;
    end else if ($test$plusargs("good")) begin
      $display("CHECK_OK"); $finish;
    end else if ($test$plusargs("fatal_bad")) begin
      $fatal(1, "CHECK_BAD");
    end else if ($test$plusargs("fatal_after_pass")) begin
      $display("CHECK_OK"); $fatal(1, "unrelated error");
    end else if ($test$plusargs("unrelated_fatal")) begin
      $display("CHECK_BAD"); $fatal(1, "unrelated error");
    end else if ($test$plusargs("hang")) begin
      forever #1 toggle = ~toggle;
    end else if ($test$plusargs("numeric")) begin
      $display("Mismatches: 1"); $finish;
`ifdef __ICARUS__
    end else if ($value$plusargs("return=%d", code)) begin
      $display("CHECK_BAD"); $finish_and_return(code);
`endif
    end else begin
      $display("CHECK_BAD"); $finish;
    end
  end
endmodule
"""


@pytest.mark.parametrize("simulator", ["iverilog", "verilator"])
def test_native_controls_keep_real_rejection_and_refuse_infrastructure_failure(
        tmp_path, simulator):
    if not shutil.which(simulator) or not shutil.which("timeout"):
        pytest.skip("native simulator and timeout required")
    if simulator == "iverilog" and not shutil.which("vvp"):
        pytest.skip("native vvp required")
    tb = tmp_path / "check.sv"
    tb.write_text(TB)
    if simulator == "iverilog":
        binary = tmp_path / "check.vvp"
        compile_cmd = ["iverilog", "-g2012", "-o", str(binary), str(tb)]
        run_cmd = ["vvp", str(binary)]
    else:
        mdir = tmp_path / "obj"
        compile_cmd = ["verilator", "--binary", "--timing", "-Wno-fatal",
                       "-Wno-WIDTH", "-Wno-CASEINCOMPLETE", "-Mdir", str(mdir),
                       "--top-module", "tb", str(tb)]
        run_cmd = [str(mdir / "Vtb")]
    built = subprocess.run(compile_cmd, cwd=tmp_path, capture_output=True, text=True,
                           timeout=120)
    assert built.returncode == 0, built.stdout + built.stderr
    cases = [
        ("good", 0, True), ("bad", 0, False), ("both", 0, False),
        ("fatal_bad", 1, False), ("fatal_after_pass", 1, None),
        ("unrelated_fatal", 1, None), ("hang", 124, None),
    ]
    if simulator == "iverilog":
        cases += [(f"return={rc}", rc, False if rc < 124 else None)
                  for rc in (1, 2, 123, 124, 127, 128, 137)]
    for mode, rc, expected in cases:
        result = subprocess.run(["timeout", "1", *run_cmd, "+" + mode],
                                cwd=tmp_path, capture_output=True, text=True, timeout=3)
        assert result.returncode == rc, (mode, result.stdout, result.stderr)
        assert S._control_marker_result(result.stdout + result.stderr, result.returncode,
                                        PASS, FAIL, simulator) is expected, mode
    result = subprocess.run([*run_cmd, "+numeric"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=3)
    assert result.returncode == 0
    assert S._control_marker_result(result.stdout + result.stderr, result.returncode,
                                    re.compile(r"Mismatches: 0\b"), None, simulator) is False


def test_legacy_control_uses_selected_verilog_dialect(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus/vvp required")
    sample = "module dut(input a, output y); assign y=a; endmodule"
    tb = tmp_path / "check.v"
    tb.write_text("""module tb;
reg a=1; wire y;
dut checker(a,y);
initial begin #1;
if(y===1'b1) $display("CHECK_OK"); else $display("CHECK_BAD");
$finish; end
endmodule
""")
    assert S._tb_is_non_discriminating(sample, tb, tmp_path, PASS, FAIL, "g2005") is False
