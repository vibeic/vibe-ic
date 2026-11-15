"""Generic native trials must retain their output and use the upstream verdict."""
import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
SPEC = importlib.util.spec_from_file_location("upstream_verdict_scorer", SCRIPT)
SCORER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCORER)


def shape_c(tmp_path, lines):
    dataset, samples = tmp_path / "inputs", tmp_path / "samples"
    dataset.mkdir()
    samples.mkdir()
    (samples / "case_sample01.sv").write_text("module TopModule; endmodule\n")
    body = "\n".join(f'    $display("{line}");' for line in lines)
    (dataset / "case_test.sv").write_text(
        "module tb; initial begin\n" + body + "\n    $finish; end endmodule\n")
    return SCORER._score_shape_c_impl(
        "case", samples, dataset, {"tb_suffix": "_test.sv"},
        {"pass_regex": r"Mismatches:\s*0\s+in\s+\d+\s+samples"})


@pytest.mark.skipif(not shutil.which("iverilog"), reason="native Icarus required")
@pytest.mark.parametrize("lines,expected", [
    (["Mismatches: 0 in 4 samples"], "PASS"),
    (["TIMEOUT", "Mismatches: 0 in 4 samples"], "FAIL"),
    (["Mismatches: 0 in 4 samples", "TIMEOUT"], "FAIL"),
    (["syntax error", "Mismatches: 0 in 4 samples"], "FAIL"),
    (["error: synthetic diagnostic", "Mismatches: 0 in 4 samples"], "FAIL"),
    (["warning: always_comb process has no sensitivities",
      "Mismatches: 0 in 4 samples"], "FAIL"),
    (["Unknown module type", "Mismatches: 0 in 4 samples"], "FAIL"),
    (["prefix Mismatches: 0 in 4 samples"], "FAIL"),
    (["Mismatches: 2 in 4 samples"], "FAIL"),
])
def test_native_shape_c_uses_upstream_result(tmp_path, lines, expected):
    assert shape_c(tmp_path, lines)["verdict"] == expected


@pytest.mark.skipif(not shutil.which("iverilog"), reason="native Icarus required")
def test_complete_simulator_stdout_is_retained(tmp_path):
    payload = "retained-output-" * 1000
    row = shape_c(tmp_path, [payload, "Mismatches: 0 in 4 samples"])
    assert row["verdict"] == "PASS"
    trials = row["native_trials"]
    stdout = "".join(Path(t["stdout"]).read_text() for t in trials)
    assert payload + "\n" in stdout
    assert "Mismatches: 0 in 4 samples\n" in stdout
    assert all(Path(t["stderr"]).is_file() for t in trials)
    assert any(t["command"][0] == "vvp" for t in trials)
    evidence = row["upstream_evidence"]
    assert payload in Path(evidence["compile_log"]).read_text()
    class Result:
        def add_result(self, _problem, _sample, record):
            self.record = record
    replay = Result()
    SCORER._upstream_analyze(replay, "case", 1, evidence["generate_log"],
                             evidence["compile_log"], evidence["verilog"])
    assert replay.record.passfail == "."


@pytest.mark.skipif(not shutil.which("iverilog"), reason="native Icarus required")
@pytest.mark.parametrize("missing_parameter", [False, True])
def test_shape_b_never_repairs_a_hidden_interface(tmp_path, missing_parameter):
    dataset, samples = tmp_path / "inputs", tmp_path / "samples"
    design = dataset / "case"
    design.mkdir(parents=True)
    samples.mkdir()
    (design / "prompt.txt").write_text("Module name: choice\n")
    if missing_parameter:
        source = "module choice(output y); assign y=1; endmodule\n"
        instance = "choice #(.MODE(1)) dut(y);"
        golden = "module reference #(parameter MODE=1)(output y); assign y=1; endmodule\n"
    else:
        source = "module choice(input b,input a,output y); assign y=a; endmodule\n"
        instance = "choice dut(1'b1,1'b0,y);"
        golden = "module reference(input a,input b,output y); assign y=a; endmodule\n"
    candidate = samples / "case.v"
    candidate.write_text(source)
    (design / "ref.v").write_text(golden)
    (design / "tb.v").write_text(
        "module tb; wire y; " + instance
        + ' initial begin #1; if(y===1) $display("TEST PASSED");'
        + ' else $display("TEST FAILED"); $finish; end endmodule\n')
    row = SCORER._score_shape_b_impl(
        "case", samples, dataset,
        {"tb_filename": "tb.v", "prompt_filename": "prompt.txt", "ref_glob": "ref.v"},
        {"pass_regex": "TEST PASSED", "fail_regex": "TEST FAILED"})
    assert row["verdict"] == "FAIL"
    assert candidate.read_text() == source


def test_fork_transport_keeps_all_source_bytes(tmp_path, monkeypatch):
    candidate, tb = tmp_path / "candidate.sv", tmp_path / "test.sv"
    candidate.write_bytes(b"// opaque byte \xff\r\nmodule dut; endmodule\r\n")
    tb.write_bytes(b'module tb; initial begin $dumpfile("wave.vcd");'
                   b' $dumpvars(0,tb); $finish; end endmodule\r\n')
    staged = []

    def fake_native(argv, **_kwargs):
        if argv[:2] == ["docker", "cp"]:
            staged.append(Path(argv[2]).read_bytes())
        out = ""
        if "bash" in argv:
            out = "__FBUILT__\nMismatches: 0 in 1 samples\n__FORKRC=0\n"
        elif "vvp" in argv:
            out = "Mismatches: 0 in 1 samples\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(SCORER.subprocess, "run", fake_native)
    SCORER._fork_iverilog_compile_run([str(candidate), str(tb)], "tb",
                                     preserve=(str(candidate),))
    assert staged == [candidate.read_bytes(), tb.read_bytes()]
