import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import _container_exec
import flow_engine_frontend as frontend
import pytest


@pytest.mark.parametrize("explicit", [True, False])
def test_public_lint_preserves_selected_container(tmp_path, monkeypatch, explicit):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "environment-tools")
    args = SimpleNamespace(project=tmp_path, entry_step="2", exit_step="2",
                           rtl_input="structured", delivery_target="rtl", route="ip",
                           container="explicit-tools" if explicit else None)
    observed = []
    engine = SimpleNamespace(run=lambda project, **kwargs:
                             observed.append(kwargs["route"]) or {})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    assert frontend.run_public(args) == 0
    assert observed[0]["container"] == ("explicit-tools" if explicit else "environment-tools")


@pytest.mark.parametrize("native_rc", [0, 1])
def test_selected_container_runs_lint_when_host_tools_are_absent(tmp_path, monkeypatch, native_rc):
    rtl = tmp_path / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input logic a, output logic y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected-tools")
    monkeypatch.setattr(frontend.shutil, "which", lambda command: None)
    calls = []

    def execute(words, **kwargs):
        assert words[:2] == ["docker", "exec"]
        calls.append(words)
        if "--json" in words:
            Path(words[words.index("--json") + 1]).write_text("[]")
        return subprocess.CompletedProcess(words, native_rc, "", "")

    monkeypatch.setattr(frontend.subprocess, "run", execute)
    result = frontend.native_lint(tmp_path)
    assert result.status == ("PASS" if native_rc == 0 else "FAIL")
    assert len(calls) == 3
    assert all("selected-tools" in words for words in calls)
    assert all(words[words.index("-u") + 1] == f"{frontend.os.getuid()}:{frontend.os.getgid()}"
               for words in calls)
    assert all(words[words.index("selected-tools") - 1] == str(tmp_path) for words in calls)
    assert all(row["ran"] and row["exit_code"] == native_rc
               for row in result.extras["native_steps"])
    assert any("verilator" in words for words in calls)
    assert any("python3" in words and any(word.endswith("rtl_hygiene_lint.py") for word in words)
               for words in calls)


def test_unselected_lint_keeps_host_tool_lookup(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setattr(frontend.shutil, "which", lambda command: None)

    def unexpected(*args, **kwargs):
        raise AssertionError("No container was selected")

    monkeypatch.setattr(_container_exec, "docker_exec_argv", unexpected)
    result = frontend.native_lint(tmp_path)
    assert result.status == "NOT_MEASURED"
    assert all(not row["ran"] for row in result.extras["native_steps"])


def test_unlaunchable_selected_container_does_not_fall_back_to_host(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected-tools")
    attempted = []

    def unavailable(command, **kwargs):
        attempted.append(command)
        raise FileNotFoundError("docker is unavailable")

    monkeypatch.setattr(frontend.subprocess, "run", unavailable)
    result = frontend.native_lint(tmp_path)
    assert result.status == "NOT_MEASURED"
    assert len(attempted) == 3
    assert all(command[:2] == ["docker", "exec"] for command in attempted)
    assert all(not row["ran"] for row in result.extras["native_steps"])


def test_legacy_lint_owner_forwards_the_selected_container(tmp_path, monkeypatch):
    import design_one_shot_runner as owner
    observed = []
    monkeypatch.setattr(frontend, "native_lint", lambda *args: observed.append(args))
    owner.step_rtl_lint_tool(tmp_path, top_name="unit", container="selected-tools")
    assert observed == [(tmp_path, "unit", "selected-tools")]


def test_unselected_lint_preserves_host_launch_errors(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setattr(frontend.shutil, "which", lambda command: command)

    def unavailable(command, **kwargs):
        raise FileNotFoundError("host executable is unavailable")

    monkeypatch.setattr(frontend.subprocess, "run", unavailable)
    with pytest.raises(FileNotFoundError, match="host executable is unavailable"):
        frontend.native_lint(tmp_path)


@pytest.mark.parametrize("native_rc,stdout,stderr", [
    (1, "", "Error response from daemon: No such container: selected-tools\n"),
    (127, 'OCI runtime exec failed: exec failed: unable to start container process: '
          'exec: "verilator": executable file not found in $PATH\n', ""),
], ids=["daemon-missing-container", "oci-missing-executable"])
def test_selected_container_nonlaunch_does_not_emit_native_metrics(
        tmp_path, monkeypatch, native_rc, stdout, stderr):
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected-tools")
    monkeypatch.setattr(frontend.shutil, "which", lambda command: None)
    calls = []

    def unavailable(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, native_rc, stdout, stderr)

    monkeypatch.setattr(frontend.subprocess, "run", unavailable)
    result = frontend.native_lint(tmp_path)
    assert len(calls) == 3
    assert all(command[:2] == ["docker", "exec"] for command in calls)
    assert result.status == "NOT_MEASURED"
    assert result.extras["metrics"] == {}
    assert result.extras["exit_code"] is None
    assert all(not row["ran"] and row["exit_code"] is None
               and row["status"] == "NOT_MEASURED" for row in result.extras["native_steps"])
    for path in (tmp_path / "reports/phase2/lint").glob("native-*.log"):
        assert path.read_text() == stdout + stderr


def test_selected_container_preserves_native_design_failure(tmp_path, monkeypatch):
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    declaration = tmp_path / "plugin_output/declaration.json"
    declaration.parent.mkdir()
    declaration.write_text(json.dumps({"top_module": "unit"}))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected-tools")
    monkeypatch.setattr(frontend.shutil, "which", lambda command: None)

    def execute(command, **kwargs):
        assert command[:2] == ["docker", "exec"]
        if "verilator" in command:
            diagnostic = f"%Error: {rtl}:1: syntax error\n%Error: Exiting due to 1 error(s)\n"
            return subprocess.CompletedProcess(command, 1, "", diagnostic)
        Path(command[command.index("--json") + 1]).write_text("[]")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(frontend.subprocess, "run", execute)
    result = frontend.native_lint(tmp_path)
    assert result.status == "FAIL"
    assert result.extras["exit_code"] == 1
    assert result.extras["metrics"]["design__lint_error__count"] == 1
    assert result.extras["native_steps"][0]["ran"] is True
    assert result.extras["native_steps"][0]["exit_code"] == 1
