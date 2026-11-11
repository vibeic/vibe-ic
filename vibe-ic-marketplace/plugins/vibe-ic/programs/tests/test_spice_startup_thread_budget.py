"""A copied PDK startup retains its bytes except the actual CPU budget."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import path_spice_tool as pst
import flow_native_adapters as adapters


PROFILE = (b"set ngbehavior=hsa\r\nset skywaterpdk\r\nset ng_nomodcheck\r\n"
           b"* CPU processor cores available\r\nset num_threads = 8\r\n"
           b"* set num_threads=99\r\noption noinit\r\noption klu\r\n"
           b"* optran 0 0 0 100p 1n 0\r\n")


def test_model_startup_uses_allowed_cpus_without_changing_other_bytes(tmp_path, monkeypatch):
    tech = tmp_path / "tech"
    tech.mkdir()
    (tech / "models.ngspice").write_text(".lib ss\n.model native_diode d\n.endl ss\n")
    profile = tech / "spinit"
    profile.write_bytes(PROFILE)
    monkeypatch.setattr(adapters, "container_cpus", lambda: 4)
    out = tmp_path / "run/models.sp"
    pst.model_file(tech, "/pdk", "ngspice", "cells__ss_100C.lib",
                   {"native_diode"}, 100, out)
    assert (out.parent / ".spiceinit").read_bytes() == PROFILE.replace(
        b"set num_threads = 8", b"set num_threads = 4")
    assert profile.read_bytes() == PROFILE


@pytest.mark.parametrize("cpus, parallelism, threads", [(4, 3, 1), (16, 3, 5), (1, 3, 1),
                                                      (4, 2, 2), (8, 1, 8)])
def test_parallel_paths_share_only_the_thread_value(tmp_path, monkeypatch, cpus, parallelism, threads):
    profile, startup = tmp_path / "spinit", tmp_path / ".spiceinit"
    profile.write_bytes(PROFILE)
    monkeypatch.setattr(adapters, "container_cpus", lambda: cpus)
    pst._copy_ngspice_startup(profile, startup, parallelism)
    assert startup.read_bytes() == PROFILE.replace(b"set num_threads = 8",
                                                  f"set num_threads = {threads}".encode())
    assert profile.read_bytes() == PROFILE


def test_rebudgeting_existing_run_does_not_lose_its_profile(tmp_path, monkeypatch):
    startup = tmp_path / ".spiceinit"
    startup.write_bytes(PROFILE)
    monkeypatch.setattr(adapters, "container_cpus", lambda: 4)
    pst._copy_ngspice_startup(startup, startup, 3)
    assert startup.read_bytes() == PROFILE.replace(b"set num_threads = 8", b"set num_threads = 1")


def test_missing_pdk_profile_removes_stale_run_startup(tmp_path):
    startup = tmp_path / ".spiceinit"
    startup.write_bytes(PROFILE)
    pst._copy_ngspice_startup(tmp_path / "absent-spinit", startup)
    assert not startup.exists()


def test_profile_without_thread_declaration_is_not_extended(tmp_path, monkeypatch):
    profile, startup = tmp_path / "spinit", tmp_path / ".spiceinit"
    data = b"set ngbehavior=hsa\noption klu\n"
    profile.write_bytes(data)
    monkeypatch.setattr(adapters, "container_cpus", lambda: 4)
    pst._copy_ngspice_startup(profile, startup, 3)
    assert startup.read_bytes() == data
