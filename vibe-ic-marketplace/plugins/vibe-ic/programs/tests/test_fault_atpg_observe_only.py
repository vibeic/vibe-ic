"""Fault verdicts require native measurements and use native generation defaults without a declared target."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

import fault_atpg_run as fault
import fault_output_activation as activation


@pytest.mark.parametrize("target,native_code,ratio,population,expected", [
    (None, 0, .6, 10, 0), (95, 0, .6, 10, 1), (90, 0, .6, 10, 1),
    (None, 1, .6, 10, 1), (None, 139, .6, 10, 1),
    (None, 0, None, 10, 2), (None, 0, .6, 0, 2), (None, 0, 150, 10, 2),
    (None, 0, 0, 10, 0),
    (0, 0, None, 10, 2), (0, 0, 0, 10, 0),
    (0, 1, .6, 10, 1), (95, 1, 1, 10, 1),
    (0, 0, .6, 0, 2), (0, 0, 150, 10, 2),
])
def test_observe_only_uses_native_default_and_requires_a_native_measurement(tmp_path, monkeypatch, target, native_code, ratio, population, expected):
    synth = tmp_path / "phase2/stage2/synth"
    dft = tmp_path / "phase2/stage2/dft"
    synth.mkdir(parents=True)
    dft.mkdir()
    (synth / "netlist.v").write_text("module core(input clk,input d,output q); MYDFF u0(.C(clk),.D(d),.Q(q)); endmodule\n")
    (dft / "cut_netlist.v").write_text("module core(input d,input u0,output q); assign q=d; endmodule\n")
    calls, recoveries = [], []

    def run(project, command, **kwargs):
        text = " ".join(command)
        calls.append(text)
        if text.startswith("fault cut"):
            return 0, "", ""
        if "fault atpg" not in text:
            return 1, "", ""
        if ratio is not None:
            points = "".join(f"- n{n}\n" for n in range(population))
            (dft / "coverage.yml").write_text(f"ratio: {ratio}\nfaultPoints:\n{points}")
            (dft / "tv.json").write_text(json.dumps({"outputs": []}))
        return native_code, "", ""

    monkeypatch.setattr(fault, "_run_docker", run)
    monkeypatch.setattr(fault, "_atpg_liberty_container_path", lambda *args: "/work/cells.lib")
    monkeypatch.setattr(activation, "activation_targets", lambda *args: ["native output"])

    def recover(project, **kwargs):
        recoveries.append(kwargs["target"])
        return {"verdict": "UNCHANGED"}

    monkeypatch.setattr(activation, "recover", recover)
    code, report = fault.run_fault(tmp_path, "phase2/stage2/synth/netlist.v", "clk", "custom",
        target, 4, cell_model_override="/work/cells.v", dff_cells_override="MYDFF", run_transition=False)
    assert code == expected
    assert report["target_pct"] == target
    generation_target = target
    assert report["generation_target_pct"] == generation_target
    for command in calls:
        if "fault atpg" in command:
            assert (f"-m {target}" in command) if target is not None else " -m " not in command
    if target is not None and native_code == 0 and ratio is not None and 0 <= ratio * 100 < target and population:
        assert recoveries == [generation_target]
    else:
        assert not recoveries
    if ratio is not None:
        assert report["coverage_pct"] == (ratio * 100 if ratio <= 1 else ratio)
    if native_code or expected == 2:
        assert report["coverage_measured"] is False
        assert report["stuck_at_ge_target"] is None
    elif target is None:
        assert report["stuck_at_ge_target"] is None
    else:
        assert report["stuck_at_ge_target"] == (expected == 0)
    if expected == 1:
        result = "FAIL"
    elif expected == 2:
        result = "NOT_MEASURED"
    elif target is None:
        result = "OBSERVED"
    else:
        result = "PASS"
    assert f"Result        : {result}\n" in (dft / "atpg_coverage.rpt").read_text()


@pytest.mark.parametrize("program,limit", [
    ("fault_atpg_run.py", "--min-coverage"),
    ("transition_fault_atpg_run.py", "--floor"),
    ("path_delay_fault_atpg_run.py", "--floor"),
])
def test_observation_and_an_explicit_acceptance_target_are_mutually_exclusive(program, limit):
    path = Path(__file__).resolve().parents[1] / program
    result = subprocess.run([sys.executable, str(path), "unused", "--clock", "clk",
        "--observe-only", limit, "80"], capture_output=True, text=True)
    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr
