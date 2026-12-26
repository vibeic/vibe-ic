"""Without a compiler on this host the matrix runs in the selected EDA image."""
import os
import shutil
import sys
from pathlib import Path

import pytest

import rtl_repair_contract as rc
import vibeic_temp

SOURCE = "module sample(input wire a, output wire y); assign y=a; endmodule\n"
WRONG = SOURCE.replace("assign y=a;", "assign y=missing(a);")

# Stands in for the docker client: answers inspect, and runs the tool that
# follows the image in this environment.
DOCKER = """#!{python}
import os, sys
argv = sys.argv[1:]
if argv[:2] == ["image", "inspect"]:
    print("null"); sys.exit(0)
if argv[0] == "inspect":
    print("selected:tag"); sys.exit(0)
assert argv[0] == "run" and "--pull=never" in argv and "--network=none" in argv
if os.environ.get("FAKE_DOCKER_RC"):
    sys.stderr.write("no such image\\n"); sys.exit(int(os.environ["FAKE_DOCKER_RC"]))
command = argv[argv.index("selected:tag") + 1:]
command[0] = os.environ["FAKE_IVERILOG"]
os.execv(command[0], command)
"""
COMPILER = """#!{python}
import sys
if "missing(" in open(sys.argv[-1]).read():
    sys.exit(1)
open(sys.argv[sys.argv.index("-o") + 1], "w").write("stand-in output")
"""


def matrix(candidate):
    return {"schema": rc.SCHEMA_MATRIX, "source_sha256": rc.sha256_text(SOURCE),
            "candidate_sha256": rc.sha256_text(candidate), "top": "sample",
            "supported_macros": [], "supported_parameters": [], "source_quotes": [],
            "configurations": [{"name": "default"}]}


def script(path, text):
    path.write_text(text.replace("{python}", sys.executable))
    path.chmod(0o755)
    return str(path)


@pytest.fixture(params=["stand-in", "native"])
def selected(request, tmp_path, monkeypatch):
    tool = shutil.which("iverilog")
    if request.param == "stand-in":
        tool = script(tmp_path / "compiler", COMPILER)
    elif not tool or "nosim" in tool:
        pytest.skip("native iverilog is unavailable")
    docker = script(tmp_path / "docker", DOCKER)
    monkeypatch.setenv("FAKE_IVERILOG", tool)
    # This client stands in for the isolated-image route, not for a running
    # container. Selecting a runtime would now correctly require guarded exec.
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "selected:tag")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *roots: None)
    return docker


def run(tmp_path, source):
    path = tmp_path / "sample.sv"
    path.write_text(source)
    return rc.run_elaboration_matrix(path, "sample", matrix(source), original_source=SOURCE)


@pytest.mark.parametrize(("source", "verdict"), [(SOURCE, "PASS"), (WRONG, "FAIL")])
def test_verdict_is_the_result_of_the_tool_in_the_image(tmp_path, selected, source, verdict):
    result = run(tmp_path, source)
    row, = result["configurations"]
    assert (result["verdict"], row["verdict"], row["image"]) == (verdict, verdict, "selected:tag"), result
    assert row["command"][0] == selected and (row["returncode"] == 0) == (verdict == "PASS")


def test_output_folder_is_visible_in_the_container(tmp_path, selected):
    command = run(tmp_path, SOURCE)["configurations"][0]["command"]
    assert Path(command[command.index("-o") + 1]).is_relative_to(vibeic_temp.root())
    assert f"{tmp_path / 'sample.sv'}:{tmp_path / 'sample.sv'}:ro" in command


@pytest.mark.parametrize("code", ["125", "137"])
def test_container_that_does_not_run_measures_nothing(tmp_path, selected, monkeypatch, code):
    monkeypatch.setenv("FAKE_DOCKER_RC", code)
    result = run(tmp_path, SOURCE)
    assert result["verdict"] == "NOT_MEASURED" and result["findings"][0]["code"] == "TOOL_UNAVAILABLE"


def test_no_docker_and_no_compiler_measures_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    result = run(tmp_path, SOURCE)
    assert result["verdict"] == "NOT_MEASURED" and "docker is unavailable" in result["findings"][0]["message"]


def test_compiler_on_this_host_keeps_its_path(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    tool = script(tmp_path / "compiler", COMPILER)
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *roots: tool)
    monkeypatch.setattr(rc, "_container_compiler", lambda *args: pytest.fail("no container needed"))
    row, = run(tmp_path, SOURCE)["configurations"]
    assert row["compiler_sha256"] and "image" not in row

# An independently declared existing-container stand-in. It verifies that the
# actual guarded argv goes through exec (never run), then emulates the runtime's
# shell using a neutral stand-in compiler. No Docker daemon is used.
RUNTIME_ID = "a" * 64
RUNTIME_IMAGE_ID = "sha256:" + "b" * 64
RUNTIME_IMAGE = "selected@sha256:" + "c" * 64
DOCKER_EXISTING = """#!{python}
import json, os, sys
argv = sys.argv[1:]
if argv[:2] == ["container", "inspect"]:
    assert argv[2] == "operator-runtime"
    mount = os.environ["FAKE_MOUNT_ROOT"]
    info = dict(Id=os.environ["FAKE_RUNTIME_ID"], Image=os.environ["FAKE_RUNTIME_IMAGE_ID"],
                State=dict(Running=True),
                Mounts=[dict(Type="bind", Source=mount, Destination=mount, RW=True)])
    print(json.dumps([info]))
elif argv[:2] == ["image", "inspect"]:
    assert argv[2] == os.environ["FAKE_RUNTIME_IMAGE"]
    print(json.dumps([dict(Id=os.environ["FAKE_RUNTIME_IMAGE_ID"])]))
else:
    assert argv[0] == "exec", argv
    target = argv.index(os.environ["FAKE_RUNTIME_ID"])
    assert "--workdir" in argv[:target] and "--user" in argv[:target]
    cmd = argv[target + 1:]
    assert cmd[:5] == ["timeout", "-k", "5", "30", "bash"], cmd
    assert cmd[5] == "-lc"
    if os.environ.get("FAKE_DOCKER_RC"):
        sys.stderr.write("transport refused before compiler\\n")
        sys.exit(int(os.environ["FAKE_DOCKER_RC"]))
    # The stand-in shell has no EDA login profile. Retain the controlled PATH
    # while preserving the in-runtime timeout and exact shell script.
    cmd[5] = "-c"
    os.execvp(cmd[0], cmd)
"""


@pytest.fixture(params=["stand-in"])
def existing(request, tmp_path, monkeypatch):
    import _eda_pin
    script(tmp_path / "docker", DOCKER_EXISTING)
    script(tmp_path / "iverilog", COMPILER)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "operator-runtime")
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "vibeic-temp"))
    monkeypatch.delenv("VIBEIC_EXEC_TMP", raising=False)
    monkeypatch.delenv("VIBEIC_A4_FRESH_PROBES", raising=False)
    monkeypatch.setenv("FAKE_MOUNT_ROOT", str(tmp_path))
    monkeypatch.setenv("FAKE_RUNTIME_ID", RUNTIME_ID)
    monkeypatch.setenv("FAKE_RUNTIME_IMAGE_ID", RUNTIME_IMAGE_ID)
    monkeypatch.setenv("FAKE_RUNTIME_IMAGE", RUNTIME_IMAGE)
    monkeypatch.setattr(_eda_pin, "image_reference", lambda: RUNTIME_IMAGE)
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *a: pytest.fail("no host fallback"))
    monkeypatch.setattr(rc, "_container_compiler", lambda *a: pytest.fail("no child fallback"))


@pytest.mark.parametrize(("source", "transport", "verdict"), [
    (SOURCE, "", "PASS"), (WRONG, "", "FAIL"), (SOURCE, "1", "NOT_MEASURED"),
])
def test_explicit_existing_runtime_uses_guarded_exec(tmp_path, existing, monkeypatch,
                                                   source, transport, verdict):
    monkeypatch.setenv("FAKE_DOCKER_RC", transport)
    result = run(tmp_path, source)
    row, = result["configurations"]
    assert result["verdict"] == row["verdict"] == verdict, result
    assert row["image"] == RUNTIME_IMAGE and row["container_id"] == RUNTIME_ID
    assert row["command"][:2] == ["docker", "exec"]
    assert row["native_command"][:2] == ["iverilog", "-g2012"]
    assert row["native_command"][-1] == str(tmp_path / "sample.sv")
    assert Path(row["native_command"][row["native_command"].index("-o") + 1]).is_relative_to(vibeic_temp.root())
    if verdict == "NOT_MEASURED":
        assert result["findings"][0]["code"] == "TOOL_UNAVAILABLE"
    elif verdict == "FAIL":
        assert result["findings"][0]["code"] == "CANDIDATE_ELABORATION_FAILED"
    else:
        assert result["findings"] == []
