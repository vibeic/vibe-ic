"""Retain native process streams for one scorer invocation per design."""
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
import json
import re
import subprocess
import tempfile

_current = ContextVar("score_native_trials", default=None)


def evidence_directory():
    return _current.get()["directory"]


def _bytes(value):
    return value if isinstance(value, bytes) else (value or "").encode("utf-8")


def run(command, **kwargs):
    trials = _current.get()
    if trials is None:
        return subprocess.run(command, **kwargs)
    kwargs.pop("encoding", None)
    kwargs.pop("errors", None)
    kwargs.pop("universal_newlines", None)
    kwargs["text"] = False
    number = len(trials["records"])
    record = {"command": [str(arg) for arg in command], "cwd": str(kwargs.get("cwd", "")),
              "stdout": str(trials["directory"] / f"{number:03d}.stdout"),
              "stderr": str(trials["directory"] / f"{number:03d}.stderr")}
    try:
        result = subprocess.run(command, **kwargs)
    except subprocess.TimeoutExpired as error:
        Path(record["stdout"]).write_bytes(_bytes(error.stdout))
        Path(record["stderr"]).write_bytes(_bytes(error.stderr))
        record.update(returncode=None, timed_out=True)
        trials["records"].append(record)
        raise
    except OSError as error:
        Path(record["stdout"]).write_bytes(b"")
        Path(record["stderr"]).write_bytes(b"")
        record.update(returncode=None, timed_out=False, launch_error=str(error))
        trials["records"].append(record)
        raise
    Path(record["stdout"]).write_bytes(_bytes(result.stdout))
    Path(record["stderr"]).write_bytes(_bytes(result.stderr))
    record.update(returncode=result.returncode, timed_out=False)
    trials["records"].append(record)
    return subprocess.CompletedProcess(
        command, result.returncode,
        _bytes(result.stdout).decode("utf-8"),
        _bytes(result.stderr).decode("utf-8"))


@contextmanager
def capture_processes(root, prefix="trial-"):
    Path(root).mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
    trials = {"directory": directory, "records": []}
    token = _current.set(trials)
    try:
        yield trials["records"]
    finally:
        try:
            (directory / "trials.json").write_text(
                json.dumps(trials["records"], indent=2) + "\n")
        finally:
            _current.reset(token)


def capture_trials(function):
    @wraps(function)
    def captured(design, samples, *args, **kwargs):
        if _current.get() is not None:
            return function(design, samples, *args, **kwargs)
        root = Path(samples).parent / "score_evidence"
        prefix = re.sub(r"[^A-Za-z0-9_.-]", "_", str(design)) + "-"
        with capture_processes(root, prefix) as records:
            result = function(design, samples, *args, **kwargs)
            result["native_trials"] = records
            return result
    return captured
