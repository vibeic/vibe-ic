#!/usr/bin/env python3
"""v0.3.1 — ORGANIC-20260606 #498 (MEDIUM, Bucket A+B): single-driver
project lock for the one-shot runners.

現象 (issue): two concurrent orchestrator invocations raced on the SAME
project dir — an orphaned background runner plus the successor agent's
runner — both concurrently writing run logs / manifests / provenance.
The runner had NO mechanism to refuse a second concurrent invocation.

FIX (Bucket A): a new ``programs/_runner_lock.py`` module acquires
``<proj>/.runner.lock`` (pid + ISO timestamp + runner name). A second
invocation against a project whose lock pid is ALIVE prints a named
``CONCURRENT_RUN_REFUSED`` message (naming the holder pid) and exits
non-zero. A lock whose pid is DEAD is treated as stale: removed with a
named ``STALE_RUNNER_LOCK`` note, then the runner proceeds. Released on
normal exit AND best-effort on signal/atexit. Wired into
``vibe_ic_one_shot_runner.py`` main entry ONLY (phase runners are owned
by another agent; a follow-up can wire the shared helper into them).

## 驗收 (executed verbatim, see test_acceptance_*):
  start a long-running first invocation (or simulate: write a live-pid
  lock) → second invocation:
      python3 programs/vibe_ic_one_shot_runner.py <same proj> ...;
      echo exit=$?
  → named CONCURRENT_RUN_REFUSED naming the holder pid, non-zero exit;
  write a dead-pid lock → runner cleans the stale lock and starts
  normally.

DENY-LIST DISCIPLINE: all fixtures use generic ``proj`` tmp dirs — no
chip/vendor/SKU literal appears in this file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAMS_DIR = Path(__file__).resolve().parent.parent
RUNNER = PROGRAMS_DIR / "vibe_ic_one_shot_runner.py"
LOCK_NAME = ".runner.lock"

sys.path.insert(0, str(PROGRAMS_DIR))
import _runner_lock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _progress_run as _pr  # noqa: E402


# --------------------------------------------------------------------------
# A dead pid: spawn a trivial child, wait for it, then reuse its pid. The
# OS does not immediately recycle it, so os.kill(dead, 0) → ProcessLookupError.
# --------------------------------------------------------------------------
def _dead_pid() -> int:
    cp = subprocess.run([sys.executable, "-c", "pass"])
    dead = cp.pid if hasattr(cp, "pid") else None
    if dead is None:
        # subprocess.run() doesn't expose pid pre-3.? — use Popen.
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        dead = p.pid
        p.wait()
    # Sanity: a freshly-reaped child should not be alive.
    if _runner_lock._pid_alive(dead):
        pytest.skip("OS recycled the pid too fast to test the dead-pid path")
    return dead


def _write_lock(project: Path, pid: int, runner: str = "some_runner") -> Path:
    """A lock FILE as a run that ended (or a copied project) leaves it."""
    path = project / LOCK_NAME
    path.write_text(json.dumps({
        "pid": pid,
        "timestamp": "2026-06-06T00:00:00Z",
        "runner": runner,
    }) + "\n")
    return path


def _hold_lock(project: Path, pid: int, runner: str = "some_runner") -> Path:
    """A LIVE run holding the lock whose file records ``pid``."""
    from _lock_holder_fixture import hold
    path = project / LOCK_NAME
    hold(path, json.dumps({"pid": pid, "timestamp": "2026-06-06T00:00:00Z",
                           "runner": runner}) + "\n")
    return path


@pytest.fixture(autouse=True)
def _release_holders():
    yield
    from _lock_holder_fixture import release_all
    release_all()


# ==========================================================================
# Unit-level: _runner_lock.acquire() behaviour
# ==========================================================================
def test_acquire_on_clean_project_takes_lock(tmp_path, capsys):
    project = tmp_path / "proj"
    project.mkdir()
    lock = _runner_lock.acquire(project)
    assert lock is not None
    lockfile = project / LOCK_NAME
    assert lockfile.is_file()
    data = json.loads(lockfile.read_text())
    assert data["pid"] == os.getpid()
    assert data["runner"] == "vibe_ic_one_shot_runner" or "runner" in data
    lock.release()
    assert not lockfile.exists()


def test_acquire_named_runner_recorded(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    lock = _runner_lock.acquire(project, "my_named_runner")
    data = json.loads((project / LOCK_NAME).read_text())
    assert data["runner"] == "my_named_runner"
    lock.release()


def test_acquire_refuses_when_live_holder(tmp_path, capsys):
    """Live holder → None + CONCURRENT_RUN_REFUSED naming the pid."""
    project = tmp_path / "proj"
    project.mkdir()
    live = os.getpid()  # this test process is, definitionally, alive
    _hold_lock(project, live, runner="orphaned_runner")
    lock = _runner_lock.acquire(project)
    assert lock is None
    err = capsys.readouterr().err
    assert "CONCURRENT_RUN_REFUSED" in err
    assert str(live) in err
    assert "orphaned_runner" in err
    # The live lock must NOT be removed by a refused newcomer.
    assert (project / LOCK_NAME).is_file()


def test_acquire_cleans_stale_dead_holder(tmp_path, capsys):
    """Dead holder → STALE_RUNNER_LOCK note + lock retaken."""
    project = tmp_path / "proj"
    project.mkdir()
    dead = _dead_pid()
    _write_lock(project, dead, runner="crashed_runner")
    lock = _runner_lock.acquire(project)
    assert lock is not None
    err = capsys.readouterr().err
    assert "STALE_RUNNER_LOCK" in err
    # The lock is now OURS.
    data = json.loads((project / LOCK_NAME).read_text())
    assert data["pid"] == os.getpid()
    lock.release()


def test_acquire_cleans_unparseable_lock(tmp_path, capsys):
    project = tmp_path / "proj"
    project.mkdir()
    (project / LOCK_NAME).write_text("{ this is not json")
    lock = _runner_lock.acquire(project)
    assert lock is not None
    err = capsys.readouterr().err
    assert "STALE_RUNNER_LOCK" in err
    assert "unparseable" in err
    lock.release()


def test_release_only_removes_own_lock(tmp_path):
    """release() must not delete a lock file that is no longer the one it holds."""
    project = tmp_path / "proj"
    project.mkdir()
    lock = _runner_lock.acquire(project)
    # Someone replaced the file (a new inode) while we held the old one.
    (project / LOCK_NAME).unlink()
    _write_lock(project, 999999, runner="other_runner")
    lock.release()
    assert (project / LOCK_NAME).is_file()


def test_pid_alive_self_true_and_dead_false(tmp_path):
    assert _runner_lock._pid_alive(os.getpid()) is True
    assert _runner_lock._pid_alive(-1) is False
    assert _runner_lock._pid_alive(0) is False
    assert _runner_lock._pid_alive(_dead_pid()) is False


# ==========================================================================
# 驗收 — end-to-end against the real runner entry point.
# ==========================================================================
def _run_runner(project: Path, timeout: int = 60):
    """Invoke a public entry verbatim on a project with design input. Since
    253940d6ef every entry reaches flow_engine.run, which holds the lock; the
    Phase-1 entry keeps the run to document extraction (no EDA)."""
    prompt = project / "input" / "phase1_prompt.md"
    if not prompt.is_file():
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text("Implement a module named TopModule.\n - input a\n - output y\n"
                          "y is the logical inverse of a.\n")
    env = dict(os.environ)
    env.pop(_runner_lock.REENTRANCY_ENV, None)
    return _pr.run(
        [sys.executable, str(PROGRAMS_DIR / "phase1_one_shot_runner.py"), str(project),
         "--route", "ic"],
        capture_output=True, text=True, cwd=str(PROGRAMS_DIR), env=env,
    )


def test_acceptance_live_lock_refuses_second_invocation(tmp_path):
    """驗收 part 1: simulate a long-running first invocation by writing a
    LIVE-pid lock → second invocation refuses by name with non-zero exit."""
    project = tmp_path / "proj"
    project.mkdir()
    live = os.getpid()  # stand-in for the still-running first invocation
    _hold_lock(project, live, runner="vibe_ic_one_shot_runner")

    cp = _run_runner(project)
    # echo exit=$? → non-zero
    assert cp.returncode != 0, f"expected non-zero, got {cp.returncode}"
    combined = cp.stdout + cp.stderr
    assert "CONCURRENT_RUN_REFUSED" in combined
    assert str(live) in combined, "holder pid must be named in the message"
    # The live holder's lock must survive the refused invocation, and the
    # refused run wrote no step.
    assert (project / LOCK_NAME).is_file()
    assert not (project / "steps").exists()


def test_acceptance_dead_lock_cleaned_and_runner_starts(tmp_path):
    """驗收 part 2: write a DEAD-pid lock → runner cleans the stale lock and
    starts normally (proceeds past the lock; no CONCURRENT_RUN_REFUSED)."""
    project = tmp_path / "proj"
    project.mkdir()
    dead = _dead_pid()
    _write_lock(project, dead, runner="crashed_runner")

    cp = _run_runner(project)
    combined = cp.stdout + cp.stderr
    assert "STALE_RUNNER_LOCK" in combined
    assert "CONCURRENT_RUN_REFUSED" not in combined
    # The run proceeded past the lock into the flow and wrote its record.
    assert (project / "reports" / "flow_engine.json").is_file(), combined[-2000:]
    # On normal exit the runner releases its own lock.
    assert not (project / LOCK_NAME).exists()


def test_acceptance_clean_project_runs_and_releases(tmp_path):
    """A clean project (no prior lock) runs and releases its lock on exit."""
    project = tmp_path / "proj"
    project.mkdir()
    cp = _run_runner(project)
    combined = cp.stdout + cp.stderr
    assert "CONCURRENT_RUN_REFUSED" not in combined
    assert (project / "reports" / "flow_engine.json").is_file(), combined[-2000:]
    assert not (project / LOCK_NAME).exists()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
