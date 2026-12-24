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
sys.exit(1 if "missing(" in open(sys.argv[-1]).read() else 0)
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
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "operator-runtime")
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
    monkeypatch.setenv("PATH", str(tmp_path))
    result = run(tmp_path, SOURCE)
    assert result["verdict"] == "NOT_MEASURED" and "docker is unavailable" in result["findings"][0]["message"]


def test_compiler_on_this_host_keeps_its_path(tmp_path, monkeypatch):
    tool = script(tmp_path / "compiler", COMPILER)
    monkeypatch.setattr(rc, "_matrix_compiler", lambda *roots: tool)
    monkeypatch.setattr(rc, "_container_compiler", lambda *args: pytest.fail("no container needed"))
    row, = run(tmp_path, SOURCE)["configurations"]
    assert row["compiler_sha256"] and "image" not in row
