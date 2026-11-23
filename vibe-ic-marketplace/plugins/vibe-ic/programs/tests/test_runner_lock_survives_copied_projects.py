"""The project lock is an OS advisory lock held on an open descriptor.

Fleet projects are copied: a --from replay is seeded from the folder of a run
that was cancelled, killed or is still running elsewhere. A leftover lock file,
or a pid recorded by another container, host or pid namespace, must never
refuse a run; only a live process holding the lock on this host does.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import _runner_lock as RL  # noqa: E402

_HOLD = ("import sys, time, pathlib\n"
         "sys.path.insert(0, sys.argv[2])\n"
         "import _runner_lock as RL\n"
         "lock = RL.acquire(pathlib.Path(sys.argv[1]), 'holder_run')\n"
         "print('held' if lock else 'refused', flush=True)\n"
         "time.sleep(600)\n")


def _holder(project: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env.pop(RL.REENTRANCY_ENV, None)
    proc = subprocess.Popen([sys.executable, "-c", _HOLD, str(project), str(PROGRAMS)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
    assert proc.stdout.readline().strip() == "held"
    return proc


@pytest.fixture(autouse=True)
def _no_token(monkeypatch):
    monkeypatch.delenv(RL.REENTRANCY_ENV, raising=False)


def test_a_project_copied_from_a_killed_run_proceeds(tmp_path, capsys):
    source, copy = tmp_path / "source", tmp_path / "copy"
    source.mkdir()
    holder = _holder(source)
    try:
        shutil.copytree(source, copy)            # snapshot taken while it ran
    finally:
        holder.kill()
        holder.wait()
    recorded = json.loads((copy / RL.LOCK_FILENAME).read_text())
    assert recorded["pid"] == holder.pid
    # Even a recorded pid that is alive here (another namespace reuses numbers).
    (copy / RL.LOCK_FILENAME).write_text(json.dumps({"pid": os.getpid(), "runner": "x"}))
    lock = RL.acquire(copy, "replay")
    assert lock is not None
    assert "STALE_RUNNER_LOCK" in capsys.readouterr().err
    lock.release()
    assert not (copy / RL.LOCK_FILENAME).exists()


def test_a_dead_holder_never_refuses(tmp_path):
    holder = _holder(tmp_path)
    os.kill(holder.pid, signal.SIGKILL)
    holder.wait()
    lock = RL.acquire(tmp_path, "next_run")
    assert lock is not None
    lock.release()


def test_two_live_runs_on_one_project_second_refuses(tmp_path, capsys):
    holder = _holder(tmp_path)
    try:
        assert RL.acquire_or_reenter(tmp_path, "second_run") is None
        err = capsys.readouterr().err
        assert "CONCURRENT_RUN_REFUSED" in err and f"pid={holder.pid}" in err
    finally:
        holder.kill()
        holder.wait()


def test_a_child_of_the_holder_re_enters_but_a_stale_token_does_not(tmp_path):
    lock = RL.acquire(tmp_path, "parent_run")
    try:
        child = subprocess.run(
            [sys.executable, "-c",
             "import sys, pathlib; sys.path.insert(0, sys.argv[2]); import _runner_lock as RL;"
             "l = RL.acquire_or_reenter(pathlib.Path(sys.argv[1]), 'child');"
             "print('reentrant' if getattr(l, 'reentrant', False) else 'other')",
             str(tmp_path), str(PROGRAMS)],
            env=RL.child_env(tmp_path, held_lock=lock), capture_output=True, text=True)
        assert child.stdout.strip() == "reentrant", child.stderr
    finally:
        lock.release()
    # An unrelated run whose environment carries a token naming the live holder
    # (left over from some other run) is not that holder's descendant: refused.
    other = tmp_path / "other"
    other.mkdir()
    holder = _holder(other)
    try:
        os.environ[RL.REENTRANCY_ENV] = f"{holder.pid}:{other.resolve()}"
        assert RL.acquire_or_reenter(other, "unrelated") is None
        os.environ[RL.REENTRANCY_ENV] = f"999999:{other.resolve()}"
        assert RL.acquire_or_reenter(other, "unrelated") is None
    finally:
        os.environ.pop(RL.REENTRANCY_ENV, None)
        holder.kill()
        holder.wait()


def test_a_fanned_out_grandchild_of_the_run_re_enters(tmp_path):
    """A parent run whose step starts child engine processes on the SAME
    project, which start their own children (PPA fan-out, a step that re-enters
    the engine): every descendant re-enters through the token. Ancestry is read
    from /proc in this pid namespace, so it holds inside a container too."""
    lock = RL.acquire(tmp_path, "parent_run")
    grandchild = ("import sys, pathlib; sys.path.insert(0, sys.argv[2]); import _runner_lock as RL;"
                  "l = RL.acquire_or_reenter(pathlib.Path(sys.argv[1]), 'grandchild');"
                  "print('reentrant' if getattr(l, 'reentrant', False) else 'other')")
    child = ("import os, subprocess, sys, pathlib; sys.path.insert(0, sys.argv[2]); import _runner_lock as RL;"
             "p = pathlib.Path(sys.argv[1]); mid = RL.acquire_or_reenter(p, 'child');"
             "assert getattr(mid, 'reentrant', False), 'child did not re-enter';"
             f"r = subprocess.run([sys.executable, '-c', {grandchild!r}, sys.argv[1], sys.argv[2]],"
             " env=RL.child_env(p, held_lock=mid), capture_output=True, text=True);"
             "print(r.stdout.strip() or r.stderr)")
    try:
        done = subprocess.run([sys.executable, "-c", child, str(tmp_path), str(PROGRAMS)],
                              env=RL.child_env(tmp_path, held_lock=lock), capture_output=True, text=True)
        assert done.stdout.strip() == "reentrant", (done.stdout, done.stderr)
    finally:
        lock.release()
