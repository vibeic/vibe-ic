"""Selected-runtime regressions; native integration evidence is retained separately."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import flow_engine_frontend as frontend
import flow_config


def test_selected_container_lints_when_host_verilator_is_absent(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "unit.sv"
    source.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    monkeypatch.setattr(flow_config, "resolve_rtl_inputs", lambda _: ([source], "unit", {}))
    monkeypatch.setenv("EDA_CONTAINER", "selected-native-runtime")
    monkeypatch.delenv("VIBEIC_A4_FRESH_PROBES", raising=False)
    original_which, original_run = frontend.shutil.which, frontend.subprocess.run
    calls = []

    def available(tool):
        return None if tool == "verilator" else original_which(tool)

    def invoke(argv, **kwargs):
        if argv[0] == "docker":
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return original_run(argv, **kwargs)

    monkeypatch.setattr(frontend.shutil, "which", available)
    monkeypatch.setattr(frontend.subprocess, "run", invoke)
    result = frontend.native_lint(tmp_path)
    verilator = next(row for row in result.extras["native_steps"] if row["name"] == "verilator")
    assert verilator["status"] == "PASS" and verilator["ran"] is True
    verilator_calls = [argv for argv in calls if "verilator" in argv]
    assert len(verilator_calls) == 1
    command = verilator_calls[0]
    selected = command.index("selected-native-runtime")
    assert command[selected + 1] == "verilator"
    assert command[command.index("--top-module") + 1] == "unit"
    assert str(source) in command
    assert "--lint-only" in command and "--Wall" in command


def test_explicit_container_reaches_the_bounded_owner_route(tmp_path, monkeypatch):
    observed = []
    engine = SimpleNamespace(run=lambda project, **kw: observed.append(kw) or {})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    args = SimpleNamespace(project=tmp_path, entry_step="1", exit_step="2",
                           rtl_input="original", delivery_target="rtl", route="ip",
                           container="explicit-native-runtime")
    assert frontend.run_public(args) == 0
    assert observed[0]["route"]["container"] == "explicit-native-runtime"


def test_no_container_preserves_missing_host_tool_as_unmeasured(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "unit.sv"
    source.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    monkeypatch.setattr(flow_config, "resolve_rtl_inputs", lambda _: ([source], "unit", {}))
    for name in ["EDA_CONTAINER", "VIBEIC_EDA_CONTAINER"]:
        monkeypatch.delenv(name, raising=False)
    original = frontend.shutil.which
    monkeypatch.setattr(frontend.shutil, "which", lambda tool: None if tool == "verilator" else original(tool))
    result = frontend.native_lint(tmp_path)
    report = json.loads(Path(result.extras["native_lint"]).read_text())
    verilator = next(row for row in report["tools"] if row["name"] == "verilator")
    assert verilator["ran"] is False and verilator["exit_code"] is None


def test_inside_runtime_uses_its_local_tool_without_nested_docker(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "unit.sv"
    source.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    monkeypatch.setattr(flow_config, "resolve_rtl_inputs", lambda _: ([source], "unit", {}))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected-native-runtime")
    original_which, original_run = frontend.shutil.which, frontend.subprocess.run
    calls = []
    monkeypatch.setattr(frontend.shutil, "which",
                        lambda tool: None if tool == "docker" else "/native/verilator" if tool == "verilator" else original_which(tool))

    def invoke(argv, **kwargs):
        if argv[0] == "verilator":
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert argv[0] != "docker"
        return original_run(argv, **kwargs)

    monkeypatch.setattr(frontend.subprocess, "run", invoke)
    result = frontend.native_lint(tmp_path)
    verilator = next(row for row in result.extras["native_steps"] if row["name"] == "verilator")
    assert verilator["status"] == "PASS" and len(calls) == 1
