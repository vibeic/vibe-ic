"""The scorer must measure startup behavior present in the submitted RTL."""
import importlib.util
import shutil
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
SPEC = importlib.util.spec_from_file_location("submitted_candidate_scorer", SCRIPT)
SCORER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCORER)


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                    reason="requires native Icarus compile and simulation")
@pytest.mark.parametrize("shape", ["B", "C"])
@pytest.mark.parametrize("initializer,verdict", [
    ("", "FAIL"), ("  initial q = 0;\n", "PASS"),
    ("  initial q = 1;\n", "FAIL"),
], ids=["uninitialized", "explicit_zero", "explicit_one"])
def test_compile_preserves_submitted_register_startup(
        tmp_path, monkeypatch, shape, initializer, verdict):
    dataset, samples = tmp_path / "inputs", tmp_path / "samples"
    dataset.mkdir()
    samples.mkdir()
    candidate = samples / ("case.v" if shape == "B" else "case_sample01.sv")
    submitted = ("module TopModule(input clk, input d, output reg q);\n"
                 + initializer
                 + "  always @(posedge clk) q <= d;\nendmodule\n").encode()
    candidate.write_bytes(submitted)
    # This synthetic contract requires q=0 before any clock, then q=d at an edge.
    tb = """module tb;
  reg clk = 0;
  reg d = 1;
  wire q;
  TopModule dut(.clk(clk), .d(d), .q(q));
  initial begin
    #1;
    if (q !== 1'b0) begin
      $display("STARTUP FAILURE");
      $finish;
    end
    clk = 1;
    #1;
    if (q === 1'b1) $display("Mismatches: 0 in 1 samples");
    $finish;
  end
endmodule
"""
    if shape == "B":
        design = dataset / "case"
        design.mkdir()
        (design / "tb.v").write_text(tb)
        layout = {"tb_filename": "tb.v", "prompt_filename": "prompt.txt"}
        score = SCORER._score_shape_b_impl
    else:
        (dataset / "case_test.sv").write_text(tb)
        layout = {"tb_suffix": "_test.sv"}
        score = SCORER._score_shape_c_impl

    compiled = []
    native_run = SCORER.subprocess.run

    def observe_compiler(argv, **kwargs):
        if argv[0] == "iverilog":
            for arg in argv[1:]:
                if Path(arg).name in (candidate.name, "fixed_" + candidate.name):
                    compiled.append(Path(arg).read_bytes())
        return native_run(argv, **kwargs)

    monkeypatch.setattr(SCORER.subprocess, "run", observe_compiler)
    result = score("case", samples, dataset, layout, {"pass_regex": "Mismatches: 0 in 1 samples"})

    assert compiled == [submitted], "compiler received rewritten candidate RTL"
    assert candidate.read_bytes() == submitted
    assert result["verdict"] == verdict
