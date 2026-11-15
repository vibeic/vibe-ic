"""Native evidence retains complete streams, including output before a timeout."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

BENCHMARK = Path(__file__).resolve().parents[2] / "benchmark"
SPEC = importlib.util.spec_from_file_location("native_stream_test", BENCHMARK / "_score_native.py")
NATIVE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NATIVE)


def test_native_streams_are_complete_and_byte_exact(tmp_path):
    stdout = b"start\x00\r\n" + b"payload" * 2000 + b"\nend\n"
    stderr = b"diagnostic\r\n"
    code = f"import os; os.write(1, {stdout!r}); os.write(2, {stderr!r})"
    with NATIVE.capture_processes(tmp_path) as trials:
        process = NATIVE.run([sys.executable, "-c", code], capture_output=True,
                             text=True, timeout=10)
    assert process.returncode == 0
    assert Path(trials[0]["stdout"]).read_bytes() == stdout
    assert Path(trials[0]["stderr"]).read_bytes() == stderr
    assert json.loads((Path(trials[0]["stdout"]).parent / "trials.json").read_text()) == trials


def test_deadline_retains_already_emitted_streams(tmp_path):
    code = "import os,time; os.write(1,b'partial stdout\\n'); os.write(2,b'partial stderr\\n'); time.sleep(10)"
    with pytest.raises(subprocess.TimeoutExpired):
        with NATIVE.capture_processes(tmp_path) as trials:
            NATIVE.run([sys.executable, "-c", code], capture_output=True,
                       text=True, timeout=1)
    assert trials[0]["timed_out"] is True
    assert Path(trials[0]["stdout"]).read_bytes() == b"partial stdout\n"
    assert Path(trials[0]["stderr"]).read_bytes() == b"partial stderr\n"


def test_cocotb_retains_runner_stdout_beyond_display_tail(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("cocotb_stream_test", BENCHMARK / "score_cocotb_mcp.py")
    scorer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scorer)
    project = tmp_path / "project"
    rtl = project / "work/rtl/dut.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module dut; endmodule\n")
    score = project / "score/src"
    score.mkdir(parents=True)
    (score / "test_dut.py").write_text("# supplied test\n")
    (score / "test_runner.py").write_text("# supplied runner\n")
    payload = b"native-output-" * 1000

    def runner(command, **_kwargs):
        (project / "cocotb_work/results.xml").write_text(
            '<testsuites><testsuite><testcase name="check"/></testsuite></testsuites>')
        return subprocess.CompletedProcess(command, 0, payload, b"native diagnostic\n")

    monkeypatch.setattr(scorer, "_validate_mount", lambda *_: None)
    monkeypatch.setattr(scorer.subprocess, "run", runner)
    monkeypatch.setattr(sys, "argv", [str(BENCHMARK / "score_cocotb_mcp.py"),
        "--project", str(project), "--top", "dut", "--mount-root", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_status:
        scorer.main()
    assert exit_status.value.code == 0
    summary = json.loads((project / "reports/cocotb_score.json").read_text())
    assert len(summary["log_tail"]) == 2000
    trial = summary["native_trials"][0]
    assert Path(trial["stdout"]).read_bytes() == payload
    assert Path(trial["stderr"]).read_bytes() == b"native diagnostic\n"
