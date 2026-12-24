"""The native matrix must follow an explicitly selected EDA runtime."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

import rtl_repair_contract as rc

SOURCE = "module sample(input wire a, output wire y); assign y=a; endmodule\n"
MUTANT = SOURCE.replace("assign y=a;", "assign y=missing(a);")


def matrix(candidate):
    return {"schema": rc.SCHEMA_MATRIX, "source_sha256": rc.sha256_text(SOURCE),
            "candidate_sha256": rc.sha256_text(candidate), "top": "sample",
            "supported_macros": [], "supported_parameters": [], "source_quotes": [],
            "configurations": [{"name": "default"}]}


@pytest.fixture
def isolated(monkeypatch):
    for key in ("VIBEIC_EDA_CONTAINER", "VIBEIC_EDA_IMAGE", "IIC_EDA_IMAGE", "VIBEIC_CHALLENGE_BACKEND"):
        monkeypatch.delenv(key, raising=False)


def test_selected_runtime_never_falls_back_to_host(tmp_path, monkeypatch, isolated):
    candidate = tmp_path / "sample.sv"
    candidate.write_text(SOURCE)
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "unavailable-runtime-fixture")
    monkeypatch.setattr(rc.shutil, "which", lambda name: None)
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *args: pytest.fail("no host fallback"))
    assert rc.run_elaboration_matrix(candidate, "sample", matrix(SOURCE),
                                     original_source=SOURCE)["verdict"] == "NOT_MEASURED"


def test_project_local_config_cannot_choose_image(tmp_path, monkeypatch, isolated):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".bench_config.json").write_text(json.dumps({"tool_container": "untrusted"}))
    candidate = project / "sample.sv"
    candidate.write_text(SOURCE)
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *args: None)
    result = rc.run_elaboration_matrix(candidate, "sample", matrix(SOURCE),
                                        original_source=SOURCE, runtime_root=project, run_root=tmp_path)
    assert result["findings"][0]["message"] == "iverilog is unavailable"


def test_recorded_run_config_selects_native(tmp_path, monkeypatch, isolated):
    (tmp_path / ".bench_config.json").write_text(json.dumps({"tool_container": "fixture"}))
    monkeypatch.setattr(rc, "_matrix_docker", lambda: "/usr/bin/docker")
    monkeypatch.setattr(rc.subprocess, "run", lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, "sha256:" + "a"*64, ""))
    assert rc._matrix_runtime_selection(tmp_path, 2) == ("sha256:" + "a"*64, None)


def test_conflicting_image_id_refuses(tmp_path, monkeypatch, isolated):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "fixture")
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "image-fixture")
    monkeypatch.setattr(rc, "_matrix_docker", lambda: "/usr/bin/docker")
    monkeypatch.setattr(rc.subprocess, "run", lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, "sha256:" + ("a" if argv[1]=="inspect" else "b")*64, ""))
    image,error = rc._matrix_runtime_selection(tmp_path, 2)
    assert image is None and "differ" in error


def test_docker_shadow_is_rejected(tmp_path, monkeypatch, isolated):
    fake = tmp_path / "docker"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(rc.shutil, "which", lambda name: str(fake))
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "fixture")
    image,error = rc._matrix_runtime_selection(tmp_path, 2)
    assert image is None and error


@pytest.mark.skipif(not os.environ.get("VIBEIC_TEST_MATRIX_CONTAINER"), reason="requires selected real native container")
@pytest.mark.parametrize("candidate,expected", [(SOURCE,"PASS"), (MUTANT,"FAIL")])
def test_real_native_matrix_uses_protected_compiler(tmp_path, monkeypatch, isolated, candidate, expected):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", os.environ["VIBEIC_TEST_MATRIX_CONTAINER"])
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *args: pytest.fail("must execute inside EDA"))
    # The scratch path for the mounted frozen input is independent of the host pytest directory.
    path = tmp_path / "sample.sv"; path.write_text(candidate)
    result = rc.run_elaboration_matrix(path,"sample",matrix(candidate),original_source=SOURCE)
    assert result["verdict"] == expected, result
    assert result["native_runtime"]["image_id"].startswith("sha256:")
    row = result["configurations"][0]
    assert row["compiler_sha256"] and row["candidate_sha256"] == rc.sha256_text(candidate)
    assert (row["returncode"] == 0) == (expected == "PASS")
