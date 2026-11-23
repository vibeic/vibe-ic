#!/usr/bin/env python3
"""_runner_lock.py — single-driver project lock for the one-shot runners.

WHY (ORGANIC-20260606 #498): two concurrent orchestrator invocations
raced on the SAME project directory — an orphaned background runner that
was never killed/awaited, plus the successor agent's fresh runner — and
both concurrently wrote run logs / manifests / provenance into the same
``reports/`` tree, corrupting the run record. The runners had NO
mechanism to refuse a second concurrent invocation on a project already
being driven.

WHAT this module provides: an OS advisory project lock.

  - ``acquire(project, runner_name)`` opens ``<project>/.runner.lock`` and
    takes ``flock(LOCK_EX|LOCK_NB)`` on the open descriptor for the life of
    the run. The holder pid + ISO-8601 timestamp + runner name written into
    the file are DIAGNOSTICS only.
      * Another live process holds the flock -> print a named
        ``CONCURRENT_RUN_REFUSED`` message (naming the recorded holder) and
        return None. The caller exits non-zero.
      * The file exists but nobody holds the flock (the run ended or was
        killed, or the project was copied from another run, host or
        container) -> print a ``STALE_RUNNER_LOCK`` note and take it. A
        leftover file or a recorded pid never refuses a run.
  - Release removes the file while still holding the lock, then closes the
    descriptor; a crash or SIGKILL drops the lock with the process.
  - A child process of the holder re-enters through the
    ``VIBE_IC_RUNNER_LOCK_TOKEN`` env var only when the token names this
    project, the lock is held now, the file records that pid, and that pid
    is an ancestor of the child.

This is the deterministic enforcement of the field-agent-loop
**single-driver principle**: at most one runner drives a given project
directory at a time. It is chip-AGNOSTIC — it keys only on the project
path; nothing about any chip / vendor / SKU. The lock follows the kernel's
flock semantics for the filesystem holding the project (local and bind-
mounted directories: every process on the host sees it).
"""
from __future__ import annotations

import atexit
import fcntl
import json
import os
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

LOCK_FILENAME = ".runner.lock"

# ORGANIC #588 — re-entrancy token. The top orchestrator holds the
# project lock, then spawns the standalone phase runners as child
# processes. Those children now ALSO acquire the lock (so a standalone
# phase3 re-run on a live project is refused), which would deadlock the
# orchestrator against its own lock. The orchestrator therefore exports
# this env var carrying "<holder_pid>:<project_path>"; a child whose
# token matches the live lock on the SAME project re-enters (no-op lock)
# instead of being refused. chip-AGNOSTIC: pid + path only.
REENTRANCY_ENV = "VIBE_IC_RUNNER_LOCK_TOKEN"


def _token_for(project: Path, pid: int) -> str:
    return f"{pid}:{Path(project).resolve()}"

# Module-level registry of the lock this process currently holds so the
# atexit / signal handlers can release exactly what we acquired (and only
# what we acquired — never a lock another process re-took in the gap).
_HELD: Optional["RunnerLock"] = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pid_alive(pid: int) -> bool:
    """Return True if `pid` names a live process on this host.

    POSIX ``os.kill(pid, 0)`` delivers no signal but performs the
    permission/existence check:
      - no error            → process exists and we may signal it → ALIVE
      - PermissionError     → process exists, owned by another user → ALIVE
      - ProcessLookupError  → no such process → DEAD
      - other OSError       → treat as DEAD (cannot prove liveness)
    """
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_path(project: Path) -> Path:
    return Path(project) / LOCK_FILENAME


def _read_lock(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text())
    except Exception:
        # Unparseable/garbage lock file — treat as a stale artifact.
        return None


class RunnerLock:
    """A held project lock: an OS advisory lock (``flock``) on an open file
    descriptor, held for the life of this process. The kernel drops it when
    the process dies, and it means nothing in a copy of the project, so a
    leftover lock FILE or a recorded pid can never refuse a run. The pid,
    runner and time written into the file are diagnostics only."""

    def __init__(self, project: Path, runner_name: str, fd: int = -1):
        self.project = Path(project)
        self.runner_name = runner_name
        self.pid = os.getpid()
        self.path = _lock_path(self.project)
        self.fd = fd
        self._released = False

    def _write(self) -> None:
        payload = json.dumps({
            "pid": self.pid,
            "timestamp": _now_iso(),
            "runner": self.runner_name,
        }, indent=2) + "\n"
        os.ftruncate(self.fd, 0)
        os.pwrite(self.fd, payload.encode(), 0)

    def release(self) -> None:
        """Remove the file while still holding the lock, then drop the lock."""
        global _HELD
        if self._released:
            return
        self._released = True
        try:
            if self.fd >= 0 and _same_file(self.fd, self.path):
                self.path.unlink()
        except OSError:
            pass
        try:
            if self.fd >= 0:
                os.close(self.fd)  # closing the descriptor drops the flock
        except OSError:
            pass
        if _HELD is self:
            _HELD = None


def _same_file(fd: int, path: Path) -> bool:
    try:
        held, named = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino)


def _held_by_someone(path: Path) -> bool:
    """True when some live process holds the flock on ``path`` now."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _ancestors(pid: int) -> set:
    """Parent pids of ``pid`` up to init, read from /proc (empty if absent)."""
    seen = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return seen


class ReentrantLock:
    """ORGANIC #588 — a no-op lock returned when a child runner re-enters
    a project its parent orchestrator already locked. Releasing it does
    NOT touch the parent's lock file (the parent owns the lifecycle)."""

    def __init__(self, project: Path, runner_name: str, holder_pid: int):
        self.project = Path(project)
        self.runner_name = runner_name
        self.pid = os.getpid()
        self.holder_pid = holder_pid
        self.path = _lock_path(self.project)
        self.reentrant = True
        self._released = True  # never deletes the parent's file

    def release(self) -> None:
        return  # parent owns the lock lifecycle


def child_env(project: Path, held_lock=None,
              base_env: Optional[dict] = None) -> dict:
    """Return an env dict (copy of ``base_env`` or os.environ) carrying
    the re-entrancy token a spawned standalone phase runner uses to
    re-enter the live project lock rather than being refused (#588).

    When ``held_lock`` is a real :class:`RunnerLock` THIS process owns,
    the token names this pid. When it is a :class:`ReentrantLock` (this
    process is itself a delegated sub-run under a parent), the EXISTING
    token is propagated unchanged so the grandchild re-enters the
    original top holder, not this non-holding pid."""
    env = dict(os.environ if base_env is None else base_env)
    if isinstance(held_lock, ReentrantLock):
        # Propagate the inherited token (set by the real top holder).
        existing = env.get(REENTRANCY_ENV) or os.environ.get(REENTRANCY_ENV)
        if existing:
            env[REENTRANCY_ENV] = existing
            return env
    env[REENTRANCY_ENV] = _token_for(project, os.getpid())
    return env


def _install_release_handlers(lock: RunnerLock) -> None:
    """Wire atexit + SIGINT/SIGTERM so the lock is freed on the common
    teardown paths. Best-effort: a SIGKILL or hard crash leaves a stale
    lock, which the NEXT invocation cleans via the dead-pid path."""
    atexit.register(lock.release)

    def _handler(signum, _frame):
        lock.release()
        # Re-raise the default disposition so the process still exits
        # with the conventional signal semantics.
        try:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
        except Exception:
            sys.exit(1)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            # Not in main thread, or platform without the signal — skip.
            pass


def acquire(project: Path, runner_name: str = "vibe_ic_one_shot_runner",
            stream=None, declined: str = "") -> Optional[RunnerLock]:
    """Acquire the single-driver lock for ``project``.

    Returns a :class:`RunnerLock` on success, or ``None`` when the
    project is already being driven by a LIVE runner (caller must then
    exit non-zero). Messages are written to ``stream`` (default stderr).

    Behaviour:
      - live holder  → print ``CONCURRENT_RUN_REFUSED`` (naming holder
        pid + runner + timestamp), return None.
      - dead holder  → print ``STALE_RUNNER_LOCK`` note, remove stale
        file, take the lock, return it.
      - no holder    → take the lock, return it.
    """
    global _HELD
    if stream is None:
        stream = sys.stderr
    project = Path(project)
    path = _lock_path(project)
    while True:
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            # Best-effort: an unwritable project cannot be locked; proceed.
            print(f"RUNNER_LOCK_WRITE_FAILED: could not open {path} ({exc}); "
                  f"proceeding WITHOUT a lock.", file=stream)
            lock = RunnerLock(project, runner_name)
            lock._released = True
            return lock
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            data = _read_lock(path) or {}
            os.close(fd)
            print(
                f"CONCURRENT_RUN_REFUSED: project {project} is already "
                f"being driven by a live run that holds the lock on {path} "
                f"(recorded holder pid={data.get('pid', '?')}, "
                f"runner={data.get('runner', '?')}, since={data.get('timestamp', '?')}, "
                f"lock={path}). Single-driver principle: at most one "
                f"runner per project directory. Kill or wait for the "
                f"holder before re-invoking."
                + (f" Re-entry declined: {declined}; a delegated sub-run "
                   f"carries {REENTRANCY_ENV}=<holder pid>:<project>."
                   if declined else ""),
                file=stream,
            )
            return None
        if _same_file(fd, path):
            break
        os.close(fd)  # the holder removed the file between open and flock: retry
    stale = _read_lock(path) if os.fstat(fd).st_size else None
    if os.fstat(fd).st_size:
        reason = ("unparseable lock file" if stale is None
                  else f"holder pid={stale.get('pid', '?')} no longer holds it")
        print(f"STALE_RUNNER_LOCK: {path} was left by a run that ended or by a copied "
              f"project ({reason}); taking it.", file=stream)
    lock = RunnerLock(project, runner_name, fd)
    try:
        lock._write()
    except OSError:
        pass  # the flock is what guards; the text is diagnostic
    _HELD = lock
    _install_release_handlers(lock)
    return lock


def acquire_or_reenter(project: Path,
                       runner_name: str,
                       stream=None) -> Optional[object]:
    """ORGANIC #588 — the single entry point ALL four runners call
    (orchestrator + standalone phase1/2/3).

    Re-entrancy: when the ``VIBE_IC_RUNNER_LOCK_TOKEN`` env var names
    THIS project AND the named holder pid still owns a live lock file on
    it, return a :class:`ReentrantLock` (the parent orchestrator's lock
    already covers this child) instead of refusing. Otherwise behave
    exactly like :func:`acquire`:
      * live foreign holder → ``CONCURRENT_RUN_REFUSED``, return None;
      * stale holder        → ``STALE_RUNNER_LOCK``, clean + take;
      * no holder           → take the lock.

    This closes the hole where a standalone phase runner neither took
    nor honored the lock: a second standalone phase3 on a live project
    is now refused by name, while the orchestrator's own delegated
    sub-runs re-enter cleanly via the token."""
    if stream is None:
        stream = sys.stderr
    project = Path(project)
    holder_pid = reentrant_holder_pid(project)
    if holder_pid is not None:
        print(
            f"RUNNER_LOCK_REENTRANT: {runner_name} re-enters the "
            f"lock held by parent pid={holder_pid} on {project} "
            f"(#588 delegated sub-run).",
            file=stream,
        )
        return ReentrantLock(project, runner_name, holder_pid)
    return acquire(project, runner_name, stream=stream,
                   declined=reentry_decision(project)[1])


def reentrant_holder_pid(project: Path) -> Optional[int]:
    """The #588 re-entrancy decision, read-only: the pid of the parent
    whose live lock on ``project`` this process may re-enter, else None.

    It is that pid only when ``VIBE_IC_RUNNER_LOCK_TOKEN`` names THIS
    project, the named pid is alive, and the project's lock file names
    that same pid — a stale token must not bypass a real foreign lock.
    Nothing is written, so a caller that must not touch the project (a
    bounded Phase-3 window) makes the same decision as
    :func:`acquire_or_reenter`."""
    return reentry_decision(project)[0]


def reentry_decision(project: Path) -> Tuple[Optional[int], str]:
    """:func:`reentrant_holder_pid` with the reason it decided so, for a
    refusal that must say why re-entry was declined."""
    project = Path(project)
    token = os.environ.get(REENTRANCY_ENV, "")
    if not token:
        return None, f"no {REENTRANCY_ENV} token in the environment"
    try:
        holder_pid_s, holder_proj = token.split(":", 1)
        holder_pid = int(holder_pid_s)
    except (ValueError, AttributeError):
        return None, f"{REENTRANCY_ENV}={token!r} is not <pid>:<path>"
    if holder_proj != str(project.resolve()):
        return None, (f"{REENTRANCY_ENV} names project {holder_proj}, "
                      f"not {project.resolve()}")
    if holder_pid <= 0 or not _pid_alive(holder_pid):
        return None, f"{REENTRANCY_ENV} names pid {holder_pid}, not alive"
    path = _lock_path(project)
    if not _held_by_someone(path):
        return None, "no live run holds the lock on this project"
    data = _read_lock(path)
    if data is None:
        return None, "the lock file is absent or unreadable"
    try:
        lock_pid = int(data.get("pid", -1))
    except (TypeError, ValueError):
        return None, f"the lock file's pid {data.get('pid')!r} is not a pid"
    if lock_pid != holder_pid:
        return None, (f"{REENTRANCY_ENV} names pid {holder_pid}, but the "
                      f"lock is held by pid {lock_pid}")
    if Path("/proc").is_dir() and holder_pid not in _ancestors(os.getpid()):
        return None, (f"{REENTRANCY_ENV} names pid {holder_pid}, which is not "
                      f"an ancestor of this process")
    return holder_pid, f"{REENTRANCY_ENV} names the lock holder pid {holder_pid}"
