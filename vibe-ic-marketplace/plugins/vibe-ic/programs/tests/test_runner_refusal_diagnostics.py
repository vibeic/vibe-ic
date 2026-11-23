"""Producer/consumer diagnostics on neutral projects; no dataset evaluation."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import benchmark_dispatch as bd
import benchmark_io_adapter as bio
from _hostpaths import require_repo


def _argv(project):
    runner = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic",
                          "programs", "vibe_ic_one_shot_runner.py")
    return [sys.executable, str(runner), str(project), "--skip-analog",
            "--skip-hardware", "--skip-phase3", "--entry-step", "2",
            "--exit-step", "2", "--no-dashboard"]


def test_frontdoor_names_the_actual_refusal_instead_of_missing_provenance(tmp_path, monkeypatch):
    prompt = tmp_path / "input" / "phase1_prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("Describe a neutral digital block.\n")
    # Explicitly exercise a refused invocation independently of the separately
    # maintained default route policy (_solver_argv, PR #2846).
    argv = _argv(tmp_path)
    argv += ["--unrecognized-test-option"]
    monkeypatch.setattr(bd, "_solver_argv", lambda *a, **kw: list(argv))
    result = bd._ensure_phase1_frontdoor(Path(argv[1]), tmp_path,
                                        bd._RunnerBudget(1, None, 0))
    assert result["status"] == "BLOCKED"
    assert result["runner_rc"] == 2
    assert result["reason"].startswith("RUNNER_INVOCATION_REFUSED:")
    assert "unrecognized arguments: --unrecognized-test-option" in result["reason"]


def _report(project, status="PASS", *, invocation_context=None):
    report = project / "reports" / "orchestrator" / "phase2_one_shot.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    from design_one_shot_runner import _write_phase2_report
    _write_phase2_report(report, {"steps": [{"name": "rtl_gen",
                         "status": status, "detail": "neutral evidence"}]}, project,
                         invocation_context=invocation_context)
    return report


@pytest.mark.parametrize("rc", [0, 2])
def test_stale_pass_report_cannot_lend_evidence_to_a_new_invocation(
        tmp_path, monkeypatch, rc):
    report = tmp_path / "reports/flow_engine.json"
    report.parent.mkdir()
    report.write_text(json.dumps({"selected": 1, "steps": [
        {"name": "rtl_validation_and_lint", "status": "PASS"},
    ]}))
    argv = _argv(tmp_path)
    monkeypatch.setattr(bd.subprocess, "run", lambda *a, **k:
                        subprocess.CompletedProcess(a[0], rc, "", "REFUSED: NEUTRAL_INPUT: absent\n"))
    process = bd._RunnerBudget(1, None, 0).run(argv)
    monkeypatch.setattr(bio, "collect", lambda *a, **k: pytest.fail("stale evidence reached collection"))
    got = bd._collect_runner_result(process, argv, "neutral", "n", tmp_path)
    assert got["ok"] is False
    assert "REFUSED: NEUTRAL_INPUT: absent" in got["reason"]
    assert process.rc == rc
    if rc == 0:
        diagnostic = got["runner_diagnostics"]
        assert diagnostic["status"] == "NOT_MEASURED"
        assert "native_verdict" not in diagnostic
        assert "fresh_reports" not in diagnostic


def test_timeout_retains_partial_streams_and_the_failed_invocation(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_SOLVE_RUNNER_TIMEOUT_S", "1")

    def producer(argv, **_kwargs):
        raise subprocess.TimeoutExpired(argv, 1, output=b"partial stdout\n", stderr=b"partial stderr\n")

    monkeypatch.setattr(bd.subprocess, "run", producer)
    process = bd._RunnerBudget(1, None, 0).run(_argv(tmp_path))
    assert process.rc is None
    assert "TimeoutExpired" in process.error
    assert process.stdout == 'partial stdout\n'
    assert process.stderr == 'partial stderr\n'


def test_generic_budget_command_does_not_treat_its_argument_as_a_project(tmp_path):
    script = tmp_path / "writer.py"
    script.write_text("import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('complete')\n")
    output = tmp_path / "receipt.txt"
    process = bd._RunnerBudget(1, None, 0).run([sys.executable, str(script), str(output)])
    assert process.rc == 0, process.stderr
    assert output.read_text() == "complete"
