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
    resolved_in = []
    monkeypatch.setattr(flow_config, "resolve_rtl_inputs", lambda _, container=None: (
        resolved_in.append(container) or ([source], "unit", {})))
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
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
    # the top is resolved by the runtime that lints the files
    assert resolved_in == ["selected-native-runtime"]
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


_HIERARCHY = json.dumps({"modules": {
    "unit": {"attributes": {"top": "00000000000000000000000000000001"}, "cells": {}}}})


def _authored_project(tmp_path):
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "unit.sv"
    source.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    return source


def _runtime(monkeypatch, *, host_yosys, docker):
    import shutil
    original = shutil.which

    def available(tool, *args, **kwargs):
        if tool == "yosys":
            return "/host/bin/yosys" if host_yosys else None
        if tool == "docker":
            return "/host/bin/docker" if docker else None
        return original(tool, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", available)
    monkeypatch.delenv("VIBEIC_A4_FRESH_PROBES", raising=False)
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setenv("EDA_CONTAINER", "selected-native-runtime")


def test_selected_container_resolves_the_authored_top_when_host_yosys_is_absent(
        tmp_path, monkeypatch):
    """Native lint stayed NOT_MEASURED on a host without Yosys although the
    container that lints the same files had been selected: only the top
    resolver ignored the selection."""
    source = _authored_project(tmp_path)
    _runtime(monkeypatch, host_yosys=False, docker=True)
    calls = []

    def invoke(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, _HIERARCHY, "")

    monkeypatch.setattr(flow_config.subprocess, "run", invoke)
    files, top, _ = flow_config.resolve_rtl_inputs(tmp_path)
    assert top == "unit" and files == [source]
    command = calls[0]
    assert command[0] == "docker"
    selected = command.index("selected-native-runtime")
    assert command[selected + 1] == "yosys"
    assert command[-1].endswith("write_json /dev/stdout") and str(source) in command[-1]
    assert str(source.parent) in command            # the container starts where the RTL is
    recorded = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert recorded["top_module"] == "unit"


def test_host_yosys_still_resolves_the_top_when_it_is_installed(tmp_path, monkeypatch):
    _authored_project(tmp_path)
    _runtime(monkeypatch, host_yosys=True, docker=True)
    calls = []

    def invoke(argv, **kwargs):
        calls.append(argv)
        target = argv[-1].rsplit("write_json ", 1)[1]
        Path(target.strip("'")).write_text(_HIERARCHY)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(flow_config.subprocess, "run", invoke)
    assert flow_config.resolve_rtl_inputs(tmp_path).top == "unit"
    assert calls[0][0] == "yosys" and "docker" not in calls[0]


def test_inside_the_runtime_the_top_is_resolved_without_nested_docker(tmp_path, monkeypatch):
    _authored_project(tmp_path)
    _runtime(monkeypatch, host_yosys=False, docker=False)
    calls = []

    def invoke(argv, **kwargs):
        calls.append(argv)
        raise FileNotFoundError(2, "No such file or directory", "yosys")

    monkeypatch.setattr(flow_config.subprocess, "run", invoke)
    try:
        flow_config.resolve_rtl_inputs(tmp_path)
    except FileNotFoundError as exc:
        assert "Native Yosys top resolution is unavailable" in str(exc)
    else:
        raise AssertionError("an absent tool must stay unresolved, not guessed")
    assert calls[0][0] == "yosys"


def test_an_unreachable_selected_container_is_unavailable_not_a_design_verdict(
        tmp_path, monkeypatch):
    _authored_project(tmp_path)
    _runtime(monkeypatch, host_yosys=False, docker=True)
    monkeypatch.setattr(flow_config.subprocess, "run", lambda argv, **kw: (
        subprocess.CompletedProcess(argv, 1, "", "Error response from daemon: No such container")))
    try:
        flow_config.resolve_rtl_inputs(tmp_path)
    except FileNotFoundError as exc:
        assert "unavailable in the selected container selected-native-runtime" in str(exc)
    else:
        raise AssertionError("a missing container is not a resolved top")


def test_a_native_hierarchy_error_in_the_container_keeps_its_own_diagnostic(
        tmp_path, monkeypatch):
    _authored_project(tmp_path)
    _runtime(monkeypatch, host_yosys=False, docker=True)
    monkeypatch.setattr(flow_config.subprocess, "run", lambda argv, **kw: (
        subprocess.CompletedProcess(argv, 1, "", "ERROR: Module `\\missing' not found")))
    try:
        flow_config.resolve_rtl_inputs(tmp_path)
    except FileNotFoundError as exc:
        assert "could not resolve the RTL-authored top" in str(exc) and "missing" in str(exc)
    else:
        raise AssertionError("a failed hierarchy check must not yield a top")
