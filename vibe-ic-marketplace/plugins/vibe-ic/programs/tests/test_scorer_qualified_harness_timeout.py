"""A timeout waiver requires a measured reference timeout and zero mismatches."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
SPEC = importlib.util.spec_from_file_location("qualified_timeout_scorer", SCRIPT)
SCORER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCORER)
LABEL = "PASS (harness timeout: the reference also times out)"
pytestmark = pytest.mark.skipif(not shutil.which("iverilog"), reason="native Icarus required")


def make_case(tmp_path, shape="C", reference_finishes=False, wrong=False, top="tb"):
    dataset, samples = tmp_path / "inputs", tmp_path / "run/samples"
    dataset.mkdir()
    samples.mkdir(parents=True)
    candidate = ("module TopModule(output value, output finished); "
                 f"assign value={int(wrong)}; assign finished=0; endmodule\n")
    reference = ("module RefModule(output value, output finished); "
                 f"assign value=0; assign finished={int(reference_finishes)}; endmodule\n")
    tb = f"""module {top};
  wire actual, expected, finished, expected_finished;
  integer errors=0;
  TopModule dut(actual, finished);
  RefModule reference(expected, expected_finished);
  initial begin
    repeat(4) begin #1; if(actual !== expected) errors=errors+1; end
    $display("Mismatches: %0d in 4 samples", errors);
    if(finished) $finish;
    #1;
    $display("TIMEOUT");
    $finish;
  end
endmodule
"""
    if shape == "C":
        (samples / "case_sample01.sv").write_text(candidate)
        (dataset / "case_ref.sv").write_text(reference)
        (dataset / "case_test.sv").write_text(tb)
        layout = {"tb_suffix": "_test.sv", "ref_suffix": "_ref.sv",
                  "prompt_suffix": "_prompt.txt", "module_name_strategy": "always_TopModule"}
    else:
        tb = tb.replace("RefModule reference(expected, expected_finished);",
                        "assign expected=0; assign expected_finished=0;")
        design = dataset / "case"
        design.mkdir()
        (samples / "case.v").write_text(candidate)
        (design / "ref.v").write_text(reference)
        (design / "tb.v").write_text(tb)
        (design / "prompt.txt").write_text("Module name: TopModule\n")
        layout = {"tb_filename": "tb.v", "ref_glob": "ref.v", "prompt_filename": "prompt.txt"}
    return dataset, samples, layout, {
        "tb_compile_with_ref": True,
        "pass_regex": r"Mismatches:\s*0\s+in\s+\d+\s+samples"}


@pytest.mark.parametrize("shape", ["C", "B"])
@pytest.mark.parametrize("reference_finishes", [False, True])
@pytest.mark.parametrize("wrong", [False, True])
def test_timeout_requires_both_measured_conditions(tmp_path, shape, reference_finishes, wrong):
    dataset, samples, layout, args = make_case(tmp_path, shape, reference_finishes, wrong)
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*.v*") if p.is_file()}
    score = SCORER._score_shape_c_impl if shape == "C" else SCORER._score_shape_b_impl
    result = score("case", samples, dataset, layout, args)
    qualified = not reference_finishes and not wrong
    assert result["verdict"] == ("PASS" if qualified else "FAIL")
    if qualified:
        assert result["verdict_label"] == LABEL
        assert result["harness_timeout"] is True
        evidence = json.loads(Path(result["harness_timeout_qualification"]).read_text())
        assert evidence["reference_timed_out"] is True
        assert evidence["candidate_compared_samples"] == 4
    assert all(Path(name).read_bytes() == contents for name, contents in before.items())


def test_reference_uses_the_same_selected_host_options(tmp_path):
    dataset, samples, layout, args = make_case(tmp_path, top="monitor")
    result = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert result["verdict"] == "PASS"
    qualification = json.loads(Path(result["harness_timeout_qualification"]).read_text())
    assert qualification["compile_options"] == ["-g2012"]
    assert qualification["simulator"] == "iverilog-host"


def test_summary_labels_and_counts_qualified_timeout(tmp_path, monkeypatch, capsys):
    dataset, samples, layout, args = make_case(tmp_path)
    run = samples.parent
    (run / "problems.list").write_text("case\n")
    monkeypatch.setattr(SCORER, "_load_bench", lambda _name: {
        "title": "generic harness", "shape": "C", "layout": layout, "scorer_args": args})
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--bench", "generic",
        "--dataset", str(dataset), "--run", str(run)])
    SCORER.main()
    result = json.loads((run / "pass_at_1.json").read_text())
    assert result["passed"] == 1
    assert result["harness_timeout_pass_count"] == 1
    assert result["harness_timeout_passes"] == ["case"]
    assert LABEL in capsys.readouterr().out
    assert LABEL in (run / "score_report.md").read_text()


@pytest.mark.parametrize("replacement", [
    ('repeat(0)', 'Mismatches: %0d in 0 samples'),
    ('repeat(4)', 'Mismatches: 1 in 4 samples'),
])
def test_positive_zero_mismatch_evidence_is_required(tmp_path, replacement):
    dataset, samples, layout, args = make_case(tmp_path)
    test = dataset / "case_test.sv"
    source = test.read_text().replace('repeat(4)', replacement[0])
    source = source.replace('Mismatches: %0d in 4 samples', replacement[1])
    test.write_text(source)
    result = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert result["verdict"] == "FAIL"
    assert not result["harness_timeout"]


def test_reference_is_measured_again_after_its_input_changes(tmp_path):
    dataset, samples, layout, args = make_case(tmp_path)
    first = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert first["verdict"] == "PASS"
    reference = dataset / "case_ref.sv"
    reference.write_text(reference.read_text().replace('finished=0', 'finished=1'))
    second = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert second["verdict"] == "FAIL"
    evidence = json.loads(Path(second["harness_timeout_qualification"]).read_text())
    assert evidence["measured"] is True
    assert evidence["reference_timed_out"] is False


def test_reference_output_is_not_author_feedback(tmp_path, monkeypatch, capsys):
    dataset, samples, layout, args = make_case(tmp_path, reference_finishes=True)
    reference = dataset / "case_ref.sv"
    reference.write_text(reference.read_text().replace(
        'endmodule', 'initial $display("PRIVATE_INSTRUMENT_OUTPUT"); endmodule'))
    run = samples.parent
    (run / "problems.list").write_text("case\n")
    tasklist = run / "feedback.json"
    monkeypatch.setattr(SCORER, "_load_bench", lambda _name: {
        "title": "generic harness", "shape": "C", "layout": layout, "scorer_args": args})
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--bench", "generic",
        "--dataset", str(dataset), "--run", str(run),
        "--emit-close-loop-tasklist", str(tasklist)])
    SCORER.main()
    feedback = tasklist.read_text() + capsys.readouterr().out
    assert "PRIVATE_INSTRUMENT_OUTPUT" not in feedback
    assert '"reference_output":' not in feedback


def test_reference_wall_deadline_does_not_prove_harness_timeout(tmp_path, monkeypatch):
    dataset, samples, layout, args = make_case(tmp_path)
    native = SCORER._bounded_vvp
    calls = []

    def bounded(binary, **kwargs):
        calls.append(binary)
        if len(calls) == 1:
            return native(binary, **kwargs)
        raise SCORER.subprocess.TimeoutExpired(["vvp", str(binary)], kwargs["timeout"])

    monkeypatch.setattr(SCORER, "_bounded_vvp", bounded)
    result = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert result["verdict"] == "FAIL"
    qualification = json.loads(Path(result["harness_timeout_qualification"]).read_text())
    assert qualification["status"] == "reference_wall_timeout"
    assert qualification["reference_timed_out"] is False


@pytest.mark.parametrize("shape", ["C", "B"])
@pytest.mark.parametrize("after_timeout", [False, True])
def test_timeout_cannot_override_a_separate_failed_check(tmp_path, shape, after_timeout):
    dataset, samples, layout, args = make_case(tmp_path, shape)
    candidate = samples / ("case_sample01.sv" if shape == "C" else "case.v")
    reference = dataset / ("case_ref.sv" if shape == "C" else "case/ref.v")
    test = dataset / ("case_test.sv" if shape == "C" else "case/tb.v")
    for source, value in [(candidate, 1), (reference, 0)]:
        text = source.read_text().replace("output finished)", "output finished, output auxiliary)")
        source.write_text(text.replace("endmodule", f"assign auxiliary={value}; endmodule"))
    text = test.read_text().replace("wire actual, expected", "wire auxiliary, ref_auxiliary; wire actual, expected")
    text = text.replace("dut(actual, finished)", "dut(actual, finished, auxiliary)")
    text = text.replace("reference(expected, expected_finished)", "reference(expected, expected_finished, ref_auxiliary)")
    marker = 'if(auxiliary !== 0) $display("TEST FAILED");'
    timeout = '$display("TIMEOUT");'
    text = text.replace(timeout, timeout + marker if after_timeout else marker + timeout)
    test.write_text(text)
    args["fail_regex"] = "TEST FAILED"
    score = SCORER._score_shape_c_impl if shape == "C" else SCORER._score_shape_b_impl
    result = score("case", samples, dataset, layout, args)
    assert result["verdict"] == "FAIL", result
    raw = "".join(Path(t["stdout"]).read_text() for t in result["native_trials"])
    assert "Mismatches: 0 in 4 samples" in raw and "TEST FAILED" in raw and "TIMEOUT" in raw


@pytest.mark.parametrize("after_timeout", [False, True])
@pytest.mark.parametrize("diagnostic", ["error: unrelated check failed", "warning: always_comb process has no sensitivities"])
def test_timeout_is_not_the_only_upstream_failure(tmp_path, after_timeout, diagnostic):
    dataset, samples, layout, args = make_case(tmp_path)
    test = dataset / "case_test.sv"
    timeout = '$display("TIMEOUT");'
    message = '$display("' + diagnostic + '");'
    test.write_text(test.read_text().replace(timeout, timeout + message if after_timeout else message + timeout))
    result = SCORER._score_shape_c_impl("case", samples, dataset, layout, args)
    assert result["verdict"] == "FAIL", result


@pytest.mark.parametrize("shape", ["C", "B"])
@pytest.mark.parametrize("summary", ["  Mismatches: 1 in 4 samples", "1 / 4 failures",
                                     "Mismatches: 0 in 4 samples / Mismatches: 1 in 4 samples"])
def test_any_nonzero_comparison_summary_blocks_timeout_pass(tmp_path, shape, summary):
    dataset, samples, layout, args = make_case(tmp_path, shape)
    test = dataset / ("case_test.sv" if shape == "C" else "case/tb.v")
    test.write_text(test.read_text().replace('$display("TIMEOUT");', '$display("TIMEOUT"); $display("' + summary + '");'))
    score = SCORER._score_shape_c_impl if shape == "C" else SCORER._score_shape_b_impl
    result = score("case", samples, dataset, layout, args)
    assert result["verdict"] == "FAIL", result
