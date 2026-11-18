"""Native simulation results reach the benchmark collector without receipts."""
import json
from pathlib import Path

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter


def native_simulation(tmp_path, *, measured):
    adapter._stage_public_original("neutral", "Implement a neutral buffer.", {}, tmp_path)
    rtl = tmp_path / "phase2/stage1/rtl/neutral.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module neutral(input a,output y); assign y=a; endmodule\n")
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "flow_engine.json").write_text(json.dumps({
        "selected": 2, "verdict": "PASS" if measured else "NOT_MEASURED",
        "steps": [{"name": "rtl_authoring", "status": "PASS", "tool_ran": True, "tool_exit_code": 0},
                  {"name": "functional_simulation_and_coverage", "status": "PASS",
                   "tool_ran": True, "tool_exit_code": 0}] if measured else []}))
    argv = dispatch._solver_argv(Path(dispatch.__file__).with_name("vibe_ic_one_shot_runner.py"),
                                tmp_path, "4", "4", "ip", "original", "rtl")
    return argv, dispatch._ProcessOutcome(0, stdout="native simulation completed", stderr="")


def test_native_simulation_child_reaches_collection(tmp_path):
    argv, process = native_simulation(tmp_path, measured=True)
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["runner_diagnostics"]["status"] == "REPORTS_AVAILABLE", got
    assert got["ok"], got
    assert "module neutral" in got["completion"]


def test_native_simulation_child_requires_tool_results(tmp_path):
    argv, process = native_simulation(tmp_path, measured=False)
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["runner_diagnostics"]["status"] == "NOT_MEASURED", got
    assert got["ok"] is False


def test_touched_window_cannot_reach_collection(tmp_path, monkeypatch):
    import pytest

    native_simulation(tmp_path, measured=True)
    (tmp_path / "input/phase1_prompt.md").write_text("Implement a neutral buffer.")
    runner = tmp_path / "vibe_ic_one_shot_runner.py"
    runner.write_text("import os, sys\nfrom pathlib import Path\n"
                      "os.utime(Path(sys.argv[1]) / 'reports/flow_engine.json', None)\n"
                      "sys.exit(2)\n")
    argv = dispatch._solver_argv(runner, tmp_path, "4", "4", "ip", "original", "rtl")
    process = dispatch._RunnerBudget(1, None, 0).run(argv)
    assert process.rc == 2
    monkeypatch.setattr(adapter, "collect", lambda *a, **kw: pytest.fail("stale window reached collection"))
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["ok"] is False
    assert got["reason"].startswith("PROGRAM gates NOT_MEASURED:")


def test_native_simulation_with_partial_window_is_not_ready(tmp_path):
    native_simulation(tmp_path, measured=True)
    (tmp_path / "input/phase1_prompt.md").write_text("Implement a neutral buffer.")
    runner = tmp_path / "vibe_ic_one_shot_runner.py"
    runner.write_text("import json,sys\nfrom pathlib import Path\n"
                      "path = Path(sys.argv[1]) / 'reports/flow_engine.json'\n"
                      "report = json.loads(path.read_text())\n"
                      "report['selected_names'] = [row['name'] for row in report['steps']]\n"
                      "report['steps'] = report['steps'][:1]\n"
                      "report['run'] = 1\n"
                      "partial = path.with_suffix('.tmp')\n"
                      "partial.write_text(json.dumps(report))\n"
                      "partial.replace(path)\n")
    argv = dispatch._solver_argv(runner, tmp_path, "4", "4", "ip", "original", "rtl")
    process = dispatch._RunnerBudget(1, None, 0).run(argv)
    assert process.invocation["native_gate_evidence"]
    got = dispatch._collect_runner_result(process, argv, "rtllm", "neutral", tmp_path,
                                          supplied_rtl=True)
    assert got["ok"] is False
    assert "incomplete native Router window" in got["reason"]
