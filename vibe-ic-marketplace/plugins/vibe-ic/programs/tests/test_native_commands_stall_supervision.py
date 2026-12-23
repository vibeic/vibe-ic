"""Native step commands (`flow_native_adapters.Commands.run`) are stall-supervised.

vibe-ic#2051 (owner 2026-11-20): no clock on tool work, and a hung tool is
stopped by the stall path. `Commands.run` had neither clock nor supervision, so a
hung native tool held the whole flow. Now a progressing tool runs until it
answers; a still one raises `_progress_run.Stalled` and the row is NOT_MEASURED
naming the stall. Fake tools (bash/sleep), no EDA.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _progress_run  # noqa: E402
import flow_engine  # noqa: E402
import flow_native_adapters as adapters  # noqa: E402


def test_completed_command_keeps_streams_rc_and_log(tmp_path):
    commands = adapters.Commands(tmp_path)
    done = commands.run(["bash", "-c", "echo out; echo err >&2; exit 3"])
    assert (done.returncode, done.stdout, done.stderr) == (3, "out\n", "err\n")
    record = commands.records[-1]
    assert record["exit_code"] == 3
    assert Path(record["log"]).read_text() == "out\nerr\n"
    assert not list(tmp_path.glob("*.stderr"))


def test_input_text_and_missing_tool(tmp_path):
    commands = adapters.Commands(tmp_path)
    assert commands.run(["cat"], input_text="abc").stdout == "abc"
    assert commands.run([str(tmp_path / "no-such-tool")]) is None


def test_a_slow_but_progressing_tool_is_not_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(_progress_run, "_outer_cache", 0.6)
    commands = adapters.Commands(tmp_path)
    done = commands.run(["bash", "-c", "for i in $(seq 8); do echo tick $i; sleep 0.25; done"])
    assert done.returncode == 0 and done.stdout.count("tick") == 8


def test_a_still_tool_is_stopped_as_a_stall_not_a_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(_progress_run, "_outer_cache", 0.6)
    commands = adapters.Commands(tmp_path)
    with pytest.raises(_progress_run.Stalled):
        commands.run(["sleep", "60"])
    record = commands.records[-1]
    assert record["status"] == "NOT_MEASURED" and record["exit_code"] is None
    assert "STALLED" in record["stalled"]
    row = flow_engine.stalled_result(_progress_run.Stalled(["sleep"], 12, 0.05, 0.6, {"cpu": True}))
    assert flow_engine.evaluate(row, []) == "NOT_MEASURED"
    assert "stalled" in row.detail


def test_no_clock_in_commands_run():
    import inspect
    source = inspect.getsource(adapters.Commands.run)
    assert "timeout" not in source.replace("no clock", "")


def test_a_measured_process_reports_its_peak_and_its_own_exit(tmp_path):
    commands = adapters.Commands(tmp_path)
    commands.process = adapters.MeasuredProcess
    used = commands.run([sys.executable, "-c", "x = b'1' * (300 << 20); print(len(x))"])
    assert (used.returncode, used.stdout.strip()) == (0, str(300 << 20)) and used.peak_rss_bytes >= 300 << 20
    assert commands.run([sys.executable, "-c", "raise SystemExit(3)"]).returncode == 3
    assert commands.run([sys.executable, "-c", "import os; os.kill(os.getpid(), 9)"]).returncode == -9
    assert adapters.Commands(tmp_path).run([sys.executable, "-c", ""]).peak_rss_bytes is None
