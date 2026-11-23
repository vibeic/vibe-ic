"""A real holder for runner-lock tests: another process holding the flock.

Since the project lock is an OS advisory lock on an open descriptor, a lock
FILE alone refuses nothing; a test that needs a live holder starts one."""
import atexit
import fcntl
import os
import subprocess
import sys
from pathlib import Path

_HOLDERS = []
_SCRIPT = ("import fcntl, os, sys, time\n"
           "fd = os.open(sys.argv[1], os.O_RDWR)\n"
           "fcntl.flock(fd, fcntl.LOCK_EX)\n"
           "print('held', flush=True)\n"
           "time.sleep(600)\n")


def _held(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def hold(path: Path, text: str) -> bytes:
    """Write the diagnostic ``text`` into ``path`` and make sure a separate
    live process holds its flock. Returns the file's bytes."""
    path = Path(path)
    path.write_text(text)
    if not _held(path):
        proc = subprocess.Popen([sys.executable, "-c", _SCRIPT, str(path)],
                                stdout=subprocess.PIPE, text=True)
        assert proc.stdout.readline().strip() == "held"
        _HOLDERS.append(proc)
    return path.read_bytes()


def release_all() -> None:
    while _HOLDERS:
        proc = _HOLDERS.pop()
        proc.kill()
        proc.wait()


atexit.register(release_all)
