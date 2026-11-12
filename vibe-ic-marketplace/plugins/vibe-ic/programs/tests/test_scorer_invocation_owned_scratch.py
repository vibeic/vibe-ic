"""Native fallback scratch belongs to an invocation, never its input tree."""
import importlib.util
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
                    rtl, "unit", tb, inputs, re.compile("CHECK_PASS"), tag)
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
            if "mkdir" in argv and argv[-2] == "-p":
                owned.append(Path(argv[-1]))
        assert len(owned) == 2 and len(set(owned)) == 2
        for path in owned:
            assert path.resolve().is_relative_to(Path(os.environ["TMPDIR"]).resolve())
            assert not path.exists(), f"native build scratch was retained: {path}"
    finally:
        inputs.chmod(0o755)
