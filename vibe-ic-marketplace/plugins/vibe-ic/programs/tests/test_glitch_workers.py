import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch


@pytest.mark.parametrize("controllers, quota_files", [
    ("", {"cpu.max": "250000 100000", "job/cpu.max": "max 100000"}),
    ("cpu,cpuacct", {"cpu/cpu.cfs_quota_us": "250000", "cpu/cpu.cfs_period_us": "100000"}),
])
def test_usable_cpus_checks_parent_quota(tmp_path, monkeypatch, controllers, quota_files):
    files = {
        "/proc/self/cgroup": f"0:{controllers}:/job\n",
        **{f"/sys/fs/cgroup/{name}": value for name, value in quota_files.items()},
    }
    for name, value in files.items():
        path = tmp_path / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    monkeypatch.setattr(glitch, "Path", lambda name: tmp_path / name.lstrip("/"))
    monkeypatch.setattr(glitch.os, "sched_getaffinity", lambda pid: set(range(8)))
    assert glitch.usable_cpus() == 2


@pytest.mark.parametrize("original, expected", [
    (None, None),
    ("option klu", "option klu\nset num_threads=1\n"),
    ("set num_threads = 12 ; workers\noption klu\n", "set num_threads = 1 ; workers\noption klu\n"),
])
def test_spice_views_preserves_other_startup_settings(tmp_path, monkeypatch, original, expected):
    import path_spice_tool

    startup = tmp_path / ".spiceinit"
    if original is not None:
        startup.write_text(original)
    cells = tmp_path / "cells_folded.spice"
    cells.write_text("")
    monkeypatch.setattr(path_spice_tool, "fold_subckts", lambda *args: {"path": cells})
    monkeypatch.setattr(path_spice_tool, "model_file", lambda *args: {"path": "models.sp"})
    monkeypatch.setattr(glitch, "trimmed_models", lambda *args: "models.sp")
    libs = [{"path": "cells.lib", "supplies": {}, "temperature": 25}]
    for _ in range(2):
        glitch.spice_views(libs, [], tmp_path, "VDD", "VSS", tmp_path)
        assert (startup.read_text() if startup.is_file() else None) == expected
