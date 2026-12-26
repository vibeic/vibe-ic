"""Existing area estimate keeps raw producer outcomes, not inferred native PASS."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ppa_area_threshold_check as area
import _docker_watchdog as watchdog


@pytest.fixture
def inputs(tmp_path):
    paths = [tmp_path / name for name in ("original.sv", "optimized.sv")]
    for path in paths:
        path.write_text("module demo(input a, output y); assign y=a; endmodule\n")
    return paths


def report(cells, wires):
    return (f"{area._GENERIC_MARK}\n=== demo ===\nNumber of cells: {cells}\nNumber of wires: {wires}\n"
            f"{area._MAPPED_MARK}\n=== demo ===\nNumber of cells: {cells}\nNumber of wires: {wires}\n")


def _compare(inputs):
    return area.run_ppa_area_threshold(inputs[0], inputs[1], "demo", None, 10.0, "both", "selected")


def _transport(monkeypatch, *, failure=None, native=()):
    """Supply neutral synthetic transport/native outcomes. No EDA process runs."""
    calls = []
    actual_argv = []
    tool_results = iter(native)
    monkeypatch.setattr(area, "_docker_available", lambda: True)
    monkeypatch.setattr(area, "_container_running", lambda _name: True)
    monkeypatch.setattr(area._ce, "docker_exec_argv", lambda c, *tail: ["docker", "exec", c, *tail])

    def fake_run(argv, **_kwargs):
        stage = ("copy" if argv[1] == "cp" else
                 "mkdir" if "mkdir -p" in argv[-1] else "cleanup")
        calls.append(stage)
        if failure == (stage, "timeout"):
            raise subprocess.TimeoutExpired(argv, 1, output=b"partial-out", stderr=b"partial-err")
        if failure == (stage, "missing"):
            raise FileNotFoundError("transport executable missing")
        rc = 8 if failure == (stage, "exit") else 0
        return subprocess.CompletedProcess(argv, rc, stage + "-stdout", stage + "-stderr")

    def fake_supervisor(container, cmd, marker, *, exec_argv, **_kwargs):
        calls.append("yosys")
        argv = exec_argv(container, watchdog.supervised_container_command(cmd, "/tmp/neutral-pidfile"))
        actual_argv.append(list(argv))
        return next(tool_results)

    monkeypatch.setattr(area.subprocess, "run", fake_run)
    monkeypatch.setattr(watchdog, "run_docker_supervised", fake_supervisor)
    return calls, actual_argv


def test_successful_pair_keeps_actual_two_native_argv_and_transcripts(inputs, monkeypatch):
    before, after = report(100, 100), report(70, 80)
    calls, argv = _transport(monkeypatch, native=[(0, before, "first-stderr"),
                                                (0, after, "second-stderr")])
    rc, result = _compare(inputs)
    assert (rc, result["verdict"]) == (0, "PASS")
    assert calls == ["mkdir", "copy", "yosys", "cleanup"] * 2
    for index, (arm, raw) in enumerate((("original", before), ("optimized", after))):
        evidence = result["synthesis_execution"][arm]
        assert evidence["native_attempted"]
        assert [entry["stage"] for entry in evidence["commands"]] == calls[:4]
        entry = evidence["commands"][2]
        assert entry["argv"] == argv[index]
        assert entry["outcome"] == "SUPERVISOR_RETURNED"
        assert entry["returncode"] == entry["supervisor_returncode"] == 0
        assert entry["stdout"] == raw
        assert entry["stderr"] == ("first-stderr" if index == 0 else "second-stderr")


@pytest.mark.parametrize("stage,kind,expected", [
    ("mkdir", "exit", "EXITED"),
    ("copy", "exit", "EXITED"),
    ("mkdir", "timeout", "TIMEOUT"),
    ("copy", "timeout", "TIMEOUT"),
    ("mkdir", "missing", "NOT_STARTED"),
])
def test_transport_failure_has_no_fabricated_native_attempt(inputs, monkeypatch, stage, kind, expected):
    calls, native_argv = _transport(monkeypatch, failure=(stage, kind))
    rc, result = _compare(inputs)
    assert (rc, result["verdict"]) == (0, "NOT_APPLICABLE")
    evidence = result["synthesis_execution"]["original"]
    assert not evidence["native_attempted"] and not native_argv
    assert not result["synthesis_execution"]["optimized"]["native_attempted"]
    command = evidence["commands"][-1]
    assert command["stage"] == stage and command["outcome"] == expected
    if kind == "exit":
        assert command["returncode"] == 8
        assert command["stdout"] == stage + "-stdout"
        assert command["stderr"] == stage + "-stderr"
    else:
        assert command["returncode"] is None
        if kind == "timeout":
            assert (command["stdout"], command["stderr"]) == ("partial-out", "partial-err")
    assert "yosys" not in calls


@pytest.mark.parametrize("code,stderr", [
    (1, "ERROR: neutral native failure"),
    (124, "natural command exit"),
    # Distinct actual outcomes can produce the same supervisor return code.
    (watchdog.RC_STALLED, "natural command exit"),
    (watchdog.RC_STALLED, "watchdog stall"),
    (127, "COMMAND_NOT_FOUND: tool's own stdout-like error text"),
    (127, "COMMAND_NOT_FOUND: transport executable missing"),
])
def test_native_command_nonzero_and_supervisor_failure_are_not_erased(inputs, monkeypatch,
                                                                          code, stderr):
    stdout = "earlier native output\n" + "\n".join(f"line {n}" for n in range(12))
    calls, actual_argv = _transport(monkeypatch, native=[(code, stdout, stderr)])
    rc, result = _compare(inputs)
    # The legacy count gate remains advisory on an unavailable measurement.
    assert (rc, result["verdict"]) == (0, "NOT_APPLICABLE")
    assert "original_stat" not in result
    evidence = result["synthesis_execution"]["original"]
    assert evidence["native_attempted"]
    command = next(record for record in evidence["commands"] if record["stage"] == "yosys")
    assert command["argv"] == actual_argv[0]
    assert command["supervisor_returncode"] == code
    assert command["returncode"] == code
    assert command["outcome"] == "SUPERVISOR_RETURNED"
    assert "not distinguished" in command["returncode_scope"]
    assert command["stdout"] == stdout and command["stderr"] == stderr
    assert calls == ["mkdir", "copy", "yosys", "cleanup"]
    assert not result["synthesis_execution"]["optimized"]["native_attempted"]


def test_unavailable_tool_explicitly_not_attempted(inputs, monkeypatch):
    monkeypatch.setattr(area, "_docker_available", lambda: False)
    rc, result = _compare(inputs)
    assert (rc, result["verdict"]) == (0, "NOT_APPLICABLE")
    assert all(not value["native_attempted"] and not value["commands"]
               for value in result["synthesis_execution"].values())


def test_failed_optimized_run_keeps_both_arms_native_outcome(inputs, monkeypatch):
    before = report(100, 100)
    _transport(monkeypatch, native=[(0, before, ""), (1, "partial optimized transcript", "ERROR")])
    rc, result = _compare(inputs)
    assert (rc, result["verdict"]) == (0, "NOT_APPLICABLE")
    original, optimized = (result["synthesis_execution"][arm] for arm in ("original", "optimized"))
    assert original["commands"][2]["stdout"] == before
    assert original["commands"][2]["returncode"] == 0
    assert optimized["commands"][2]["returncode"] == 1
    assert optimized["commands"][2]["stdout"] == "partial optimized transcript"
    assert optimized["commands"][2]["stderr"] == "ERROR"


def test_cleanup_failure_is_observed_without_changing_legacy_verdict(inputs, monkeypatch):
    _transport(monkeypatch, failure=("cleanup", "exit"),
               native=[(0, report(100, 100), ""), (0, report(70, 80), "")])
    rc, result = _compare(inputs)
    assert (rc, result["verdict"]) == (0, "PASS")
    assert all(arm["commands"][-1]["stage"] == "cleanup"
               and arm["commands"][-1]["returncode"] == 8
               for arm in result["synthesis_execution"].values())
