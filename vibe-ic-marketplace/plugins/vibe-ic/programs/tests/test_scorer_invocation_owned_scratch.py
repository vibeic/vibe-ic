"""Native fallback scratch belongs to an invocation, never its input tree."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

import pytest


@pytest.fixture
def scorer(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "benchmark/score_iverilog_tb.py"
    spec = importlib.util.spec_from_file_location("scratch_scorer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    container = os.environ.get("VIBEIC_EDA_CONTAINER")
    if not container:
        pytest.skip("set VIBEIC_EDA_CONTAINER to run native fallback checks")
    module._IV13_CONTAINER = container
    monkeypatch.delenv("VIBEIC_DESIGNS_CONT_ROOT", raising=False)
    return module


@pytest.mark.parametrize("rung", [
    "text", "candidate", "fork", "text_quote", "candidate_quote", "fork_quote",
])
def test_read_only_inputs_keep_native_verdict_and_own_scratch(
        scorer, monkeypatch, tmp_path, rung):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "data.hex").write_text("a5\n")
    tb = inputs / "check.sv"
    tb.write_text('''module check;
reg [7:0] a; wire [7:0] y; reg [7:0] data[0:0];
TopModule dut(a,y);
initial begin
  $readmemh("data.hex", data); a=data[0]; #1;
  if(y!==8'ha5) $display("CHECK_FAIL"); else $display("CHECK_PASS");
  $finish;
end
endmodule
''')
    good = "module TopModule(input [7:0] a,output [7:0] y); assign y=a; endmodule\n"
    bad = "module TopModule(input [7:0] a,output [7:0] y); assign y=0; endmodule\n"
    sample = tmp_path / "sample.sv"
    if rung == "candidate_quote":
        for label, rtl in [("good", good), ("bad", bad)]:
            (inputs / f"candidate'{label}.sv").write_text(rtl)
    commands = []
    actual_run = subprocess.run

    def native_run(argv, *args, **kwargs):
        commands.append(argv)
        result = actual_run(argv, *args, **kwargs)
        if result.returncode and "bash" in argv:
            print(result.stdout, result.stderr)
        return result

    monkeypatch.setattr(scorer.subprocess, "run", native_run)
    monkeypatch.setenv("VIBEIC_DESIGNS_HOST_ROOT", str(inputs))
    scratch_name = {"fork": "scratch with spaces", "fork_quote": "scratch'quote"}.get(rung, "scratch")
    scratch_parent = tmp_path / scratch_name
    scratch_parent.mkdir()
    monkeypatch.setattr(scorer.tempfile, "tempdir", str(scratch_parent))
    inputs.chmod(0o555)
    before = {p.name: p.read_bytes() for p in inputs.iterdir()}
    try:
        for rtl, expected in [(good, True), (bad, False)]:
            scorer.tempfile.tempdir = str(scratch_parent)
            if rung == "candidate_quote":
                sample = inputs / ("candidate'good.sv" if expected else "candidate'bad.sv")
            else:
                sample.write_text(rtl)
            if rung in {"text", "text_quote"}:
                tag = "proof'quote" if rung == "text_quote" else "proof"
                result = scorer._verilator_run_text(
                    rtl, "unit", tb, inputs, re.compile("CHECK_PASS"),
                    re.compile("CHECK_FAIL"), tag)
                assert result == (True, expected)
            elif rung in {"candidate", "candidate_quote"}:
                result = scorer._verilator_compile_run(
                    "unit", str(sample), tb, inputs,
                    re.compile("CHECK_PASS"), re.compile("CHECK_FAIL"))
                assert result["verdict"] == ("PASS" if expected else "FAIL"), result
            else:
                # The fork already runs in scratch. Supply an absolute asset
                # path, preserving its existing input/cwd contract.
                fork_tb = tmp_path / "fork_check.sv"
                fork_tb.write_text(tb.read_text().replace("data.hex", str(inputs / "data.hex")))
                result = scorer._fork_iverilog_compile_run([str(sample), str(fork_tb)], "check")
                assert result is not None
                assert ("CHECK_PASS" in result) == expected, result
        assert {p.name: p.read_bytes() for p in inputs.iterdir()} == before
        shell = "\n".join(str(argv[-1]) for argv in commands if "bash" in argv)
        assert ".vibeic_scorer_tmp" not in shell
        assert "find /tmp" not in shell
        assert "/tmp/vobj_" not in shell and "/tmp/vibeic_forkiv_" not in shell
        owned = []
        for argv in commands:
            if "bash" in argv:
                tokens = shlex.split(str(argv[-1]))
                owned.extend(Path(tokens[i + 1]).parent for i, t in enumerate(tokens) if t == "-Mdir")
            if rung in {"fork", "fork_quote"} and "mkdir" in argv and argv[-2] == "-p":
                owned.append(Path(argv[-1]))
        assert len(owned) == 2 and len(set(owned)) == 2
        for path in owned:
            assert path.resolve().is_relative_to(Path(os.environ["TMPDIR"]).resolve())
            assert not path.exists(), f"native build scratch was retained: {path}"
    finally:
        inputs.chmod(0o755)


@pytest.mark.parametrize("rung", ["text", "candidate", "fork"])
def test_project_only_mount_keeps_native_verdict_and_cleans_scratch(
        scorer, monkeypatch, tmp_path, rung):
    container = os.environ.get("VIBEIC_SCRATCH_PROJECT_CONTAINER")
    project = os.environ.get("VIBEIC_SCRATCH_PROJECT_HOST")
    if not container or not project:
        pytest.skip("set the synthetic project-only container and project")
    project = Path(project)
    scorer._IV13_CONTAINER = container
    monkeypatch.setenv("VIBEIC_DESIGNS_HOST_ROOT", str(project))
    inspected = subprocess.run(["docker", "inspect", container],
                               capture_output=True, text=True, check=True)
    mounts = json.loads(inspected.stdout)[0]["Mounts"]
    assert len(mounts) == 1 and mounts[0]["Source"] == str(project)
    before = {str(p.relative_to(project)): p.read_bytes()
              for p in project.rglob("*") if p.is_file()}
    before_dirs = {str(p.relative_to(project)) for p in project.rglob("*") if p.is_dir()}
    commands = []
    actual_run = subprocess.run

    def native_run(argv, *args, **kwargs):
        result = actual_run(argv, *args, **kwargs)
        commands.append(argv)
        if result.returncode:
            print(result.stdout, result.stderr)
        return result

    monkeypatch.setattr(scorer.subprocess, "run", native_run)
    for name, expected in [("good", True), ("bad", False)]:
        sample = tmp_path / "sample.sv"
        sample.write_text((project / (name + ".sv")).read_text())
        if rung == "text":
            result = scorer._verilator_run_text(
                sample.read_text(), "unit", project / "check.sv", project,
                re.compile("CHECK_PASS"), re.compile("CHECK_FAIL"), "mount")
            assert result == (True, expected), result
        elif rung == "candidate":
            result = scorer._verilator_compile_run(
                "unit", str(sample), project / "check.sv", project,
                re.compile("CHECK_PASS"), re.compile("CHECK_FAIL"))
            assert result["verdict"] == ("PASS" if expected else "FAIL"), result
        else:
            tb = tmp_path / "fork.sv"
            tb.write_text((project / "check.sv").read_text().replace(
                '"data.hex"', '"' + scorer._to_container(str(project / "data.hex"), project) + '"'))
            result = scorer._fork_iverilog_compile_run([str(sample), str(tb)], "check")
            assert result is not None
            assert ("CHECK_PASS" in result) == expected, result
            assert "__FORKRC=0" in result, result
    assert before == {str(p.relative_to(project)): p.read_bytes()
                      for p in project.rglob("*") if p.is_file()}
    assert before_dirs == {str(p.relative_to(project)) for p in project.rglob("*") if p.is_dir()}
    cleaned = [argv[-1] for argv in commands if argv[-3:-1] == ["rm", "-rf"]]
    assert len(cleaned) == 2 and len(set(cleaned)) == 2
    for path in cleaned:
        import vibeic_temp
        assert Path(path).is_relative_to(vibeic_temp.root())
        assert not Path(path).is_relative_to(mounts[0]["Destination"])
        exists = actual_run(["docker", "exec", container, "test", "-e", path],
                            capture_output=True, text=True)
        assert exists.returncode == 1, (path, exists.stdout, exists.stderr)
