"""Only a current selected simulation window reaches candidate readiness."""
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter


def native_simulation(tmp_path, monkeypatch, *, measured, complete=True):
    adapter._stage_public_original("neutral", "Implement a neutral buffer.", {}, tmp_path)
    (tmp_path / "input/phase1_prompt.md").write_text("Implement a neutral buffer.")
    rtl = tmp_path / "phase2/stage1/rtl/neutral.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module neutral(input a,output y); assign y=a; endmodule\n")
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    names = ["rtl_authoring", "functional_simulation_and_coverage"]
    rows = [{"name": name, "status": "PASS", "tool_ran": True, "tool_exit_code": 0}
            for name in names] if measured else []
    if not complete:
        rows = rows[:1]

    def producer(argv, **kwargs):
        (reports / "flow_engine.json").write_text(json.dumps({
            "selected": len(names), "selected_names": names, "run": len(rows),
            "verdict": "PASS" if measured else "NOT_MEASURED", "steps": rows}))
        return subprocess.CompletedProcess(argv, 0, "native simulation completed", "")

    argv = dispatch._solver_argv(Path(dispatch.__file__).with_name("vibe_ic_one_shot_runner.py"),
                                tmp_path, "4", "4", "ip", "original", "rtl")
    with monkeypatch.context() as context:
        context.setattr(dispatch.subprocess, "run", producer)
        process = dispatch._RunnerBudget(1, None, 0).run(argv)
    return argv, process


def test_native_simulation_child_reaches_collection(tmp_path, monkeypatch):
    argv, process = native_simulation(tmp_path, monkeypatch, measured=True)
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["runner_diagnostics"]["status"] == "REPORTS_AVAILABLE", got
    assert got["ok"], got
    assert "module neutral" in got["completion"]


def test_native_simulation_child_requires_tool_results(tmp_path, monkeypatch):
    argv, process = native_simulation(tmp_path, monkeypatch, measured=False)
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["runner_diagnostics"]["status"] == "NOT_MEASURED", got
    assert got["ok"] is False


def test_native_simulation_without_invocation_is_not_ready(tmp_path, monkeypatch):
    argv, process = native_simulation(tmp_path, monkeypatch, measured=True)
    got = dispatch._collect_runner_result(replace(process, invocation=None), argv,
                                          "rtllm", "neutral", tmp_path, supplied_rtl=True)
    assert got["ok"] is False
    assert got["reason"].startswith("PROGRAM gates NOT_MEASURED:")


def test_native_simulation_with_partial_window_is_not_ready(tmp_path, monkeypatch):
    argv, process = native_simulation(tmp_path, monkeypatch, measured=True, complete=False)
    assert process.invocation["native_gate_evidence"]
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["ok"] is False
    assert got["reason"].startswith("PROGRAM gates NOT_MEASURED:")
