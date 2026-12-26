"""Explicit fixed invocation preserves the original marker protocol and denominator."""
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
SPEC = importlib.util.spec_from_file_location("fixed_invocation_scorer", SCRIPT)
S = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(S)

TB = """module tb;
reg a=1; wire y; dut u(a,y);
initial begin
  $printtimescale(tb); #1;
  if(y===1'b1) $display("CHECK_OK"); else $display("CHECK_BAD");
  $finish;
end
endmodule
"""


@pytest.mark.parametrize("fixed", [False, True])
def test_native_explicit_invocation_and_historical_default(tmp_path, monkeypatch, fixed):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus/vvp required")
    dataset, run = tmp_path / "inputs", tmp_path / "run"
    samples = run / "samples"
    samples.mkdir(parents=True)
    good = "module dut(input a,output y); assign y=a; endmodule"
    candidates = {
        "good": good, "bad": good.replace("y=a", "y=0"),
        "invalid": good.replace("y=a", "y="), "legacy": good,
    }
    if fixed:
        candidates.update(unsupported=good.replace("assign", "assert property (@(posedge a) a); assign"),
                          deadline=good, dual_marker=good)
    for name, rtl in candidates.items():
        design = dataset / name
        design.mkdir(parents=True)
        tb = TB.replace("dut u(", "dut checker(") if name == "legacy" else TB
        if name == "deadline":
            tb = tb.replace("$finish;", '$display("TIMEOUT"); $finish;')
        if name == "dual_marker":
            tb = tb.replace("$finish;", '$display("CHECK_BAD"); $finish;')
        (design / "tb.v").write_text(tb)
        (design / "prompt.txt").write_text("Module name: dut\n")
        (samples / (name + ".v")).write_text(rtl)
    (run / "problems.list").write_text("\n".join(candidates) + "\n")
    before = {path: path.read_bytes() for path in dataset.rglob("*") if path.is_file()}
    before.update({path: path.read_bytes() for path in samples.iterdir()})
    monkeypatch.setattr(S, "_load_bench", lambda _: {
        "shape": "B", "title": "neutral protocol",
        "layout": {"prompt_filename": "prompt.txt", "tb_filename": "tb.v"},
        "scorer_args": {"pass_regex": "CHECK_OK", "fail_regex": "CHECK_BAD",
                        "verify_discriminating": fixed},
        "scorer_substitution_gap": ["bad"] if fixed else [],
    })
    argv = [str(SCRIPT), "--bench", "synthetic", "--dataset", str(dataset), "--run", str(run)]
    if fixed:
        argv += ["--fixed-backend", "iverilog", "--fixed-language", "g2012",
                 "--fixed-default-timescale", "1ns/1ns", "--fixed-source", "declared invocation"]

        def unexpected(*_args, **_kwargs):
            pytest.fail("fixed mode used a fallback, reference, stub, or denominator exclusion")

        for helper in ("_primary_tool_disqualified_escalation", "_verilator_compile_run",
                       "_compile_with_tb_dialect", "_shape_b_timeout_rule",
                       "_golden_ref_fails_own_tb_runtime", "_unsatisfiable_tb_compile_audit_shape_b",
                       "_tb_is_non_discriminating", "apply_scorer_substitution_gap"):
            monkeypatch.setattr(S, helper, unexpected)
    monkeypatch.setattr(sys, "argv", argv)
    S.main()
    assert all(path.read_bytes() == data for path, data in before.items())
    report = json.loads((run / "pass_at_1.json").read_text())
    rows = {row["design"]: row for row in report["results"]}
    assert report["total"] == len(candidates)
    assert report["skipped_scorer_gap"] == 0
    assert rows["good"]["verdict"] == "PASS"
    assert rows["bad"]["verdict"] == rows["invalid"]["verdict"] == "FAIL"
    if not fixed:
        assert rows["legacy"]["verdict"] == "PASS"
        assert rows["legacy"]["tool"] == "iverilog-g2005"
        assert "fixed_invocation" not in report
        assert report["passed"] == 2
        assert report["passed_discriminating"] is None
        assert report["pass_at_1_discriminating_pct"] is None
        assert report["discrimination_audit_status"] == "NOT_MEASURED"
        return
    assert report["fixed_not_measured"] == 1
    assert report["fixed_invocation"]["default_timescale"] == "1ns/1ns"
    assert report["passed"] == 1
    for metric in ("non_discriminating_tb_passes", "non_discriminating_tb_designs",
                   "passed_discriminating", "pass_at_1_discriminating_pct"):
        assert report[metric] is None
    assert report["discrimination_audit_status"] == "NOT_MEASURED"
    assert "Discriminating-only results: NOT_MEASURED" in (run / "score_report.md").read_text()
    assert rows["unsupported"]["measurement_status"] == "NOT_MEASURED"
    assert rows["deadline"]["reason"] == "sim_timeout"
    assert rows["dual_marker"]["verdict"] == "FAIL"
    for name, row in rows.items():
        trials = row["native_trials"]
        assert len(trials) == (2 if name in {"good", "bad", "deadline", "dual_marker"} else 1)
        assert trials[0]["command"][:3] == ["iverilog", "-g2012", "-c"]
        if len(trials) == 2:
            assert "1ns / 1ns" in Path(trials[1]["stdout"]).read_text()


def test_fixed_dispatch_rejects_golden_capture_before_exports(monkeypatch):
    import benchmark_dispatch as dispatch

    monkeypatch.setattr(dispatch, "_entry", lambda _: {"shape": "B"})
    monkeypatch.setattr(dispatch, "_dispatch_format",
                        lambda *_args, **_kwargs: pytest.fail("entered scoring path"))
    with pytest.raises(SystemExit, match="cannot be combined with --capture-golden"):
        dispatch.cmd_score("synthetic", "unused", None, capture_golden=True,
                           fixed_backend="iverilog", fixed_language="g2012",
                           fixed_source="declared invocation")
