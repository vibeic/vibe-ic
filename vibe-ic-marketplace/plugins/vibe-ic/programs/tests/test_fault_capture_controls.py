"""Interface checks only; mocked execution does not measure native coverage."""
import json
from pathlib import Path
import shlex
import subprocess
from types import SimpleNamespace

import pytest
import yaml

import fault_atpg_run as fault
import fault_output_activation as activation


RESET_CASES = [("domain_hold", 0), ("hold_control", 1)]


def _values(argv, option):
    return [argv[index + 1] for index, word in enumerate(argv) if word == option]



def _producer(tmp_path, monkeypatch, signal="hold_control", inactive=1,
              mode="normal", recovery=False):
    synth = tmp_path / "phase2/stage2/synth"
    synth.mkdir(parents=True)
    netlist = synth / "netlist.v"
    netlist.write_text(f"module core(input clk,input {signal},input d,input se,input si,output y);\n"
        f"MYDFF f0(.CLK(clk),.RN({signal}),.D(d),.Q(y));\nendmodule\n")
    reset_port = "" if mode == "absent" else signal + ","
    reset_decl = "" if mode == "absent" else f"input {signal};\n"
    expression = f"f0 ^ (d & {signal})" if mode == "normal" else "f0 ^ d"
    cut_source = (f"module core(clk,{reset_port}d,f0,se,si,y,\\f0.d );\n"
        + "input clk;\n" + reset_decl
        + "input d;\ninput f0;\ninput se;\ninput si;\noutput y;\noutput \\f0.d ;\n"
        + f"assign y = {expression};\nassign \\f0.d  = d;\nendmodule\n")
    cut = tmp_path / "phase2/stage2/dft/cut_netlist.v"
    commands, requests = [], []
    liberty = ('library(t) { cell(MYDFF) { ff(IQ,IQN) { clocked_on:"CLK"; '
               'next_state:"D"; clear:"' + ("!RN" if inactive else "RN") + '"; } } }\n')
    monkeypatch.setattr(fault, "_atpg_liberty_container_path",
        lambda *args: "/work/cells.lib" if recovery else None)

    def execute(project, command, **kwargs):
        words = shlex.split(" ".join(map(str, command)))
        if words[:2] == ["fault", "cut"]:
            cut.parent.mkdir(parents=True, exist_ok=True)
            cut.write_text(cut_source)
            return 0, "", ""
        if words[:1] == ["cat"]:
            return 1, "", "fixture has no liberty report"
        starts = [index for index in range(len(words) - 1)
                  if words[index:index + 2] == ["fault", "atpg"]]
        if not starts:
            return 1, "unit executor did not execute this tool", ""
        commands.append(words[starts[0]:])
        if not recovery:
            return 64, "", "unit executor: native generation unavailable"
        points = ["d", "f0", "y"] + ([signal] if mode == "normal" else [])
        (cut.parent / "coverage.yml").write_text(yaml.safe_dump({"faultPoints": points,
            "sa0Covered": [], "sa1Covered": points[:], "ratio": .5}))
        names = ([signal] if mode == "normal" else []) + ["d", "f0"]
        port = lambda name, direction: {"name": name, "from": 0, "to": 0, "polarity": direction}
        (cut.parent / "tv.json").write_text(json.dumps({
            "inputs": [port(name, "input") for name in names],
            "outputs": [port("y", "output")],
            "coverageList": [{"vector": [["+", inactive if name == signal else 0]
                                           for name in names]}]}))
        return 0, "unit fixture below declared acceptance target", ""

    def not_recovered(project, **kwargs):
        requests.append(kwargs)
        return {"verdict": "NOT_RECOVERED"}

    monkeypatch.setattr(fault, "_run_docker", execute)
    monkeypatch.setattr(fault, "_atpg_reset_bypass_name",
        lambda path, reset, clock: (fault._ATPG_NO_RESET_BYPASS if mode in ("normal", "absent") else signal,
                                   "unit fixture classification"))
    if recovery:
        monkeypatch.setattr(activation, "recover", not_recovered)

    def run(**overrides):
        arguments = dict(project=tmp_path, netlist_rel="phase2/stage2/synth/netlist.v",
            clock="clk", pdk="custom", min_coverage=95 if recovery else None,
            tv_count=4, reset=signal, reset_active_low=bool(inactive),
            cell_model_override="/work/cells.v", dff_cells_override="MYDFF",
            run_transition=False, bypassing=["se=0", "si=0"])
        arguments.update(overrides)
        return fault.run_fault(**arguments)

    return SimpleNamespace(run=run, commands=commands, requests=requests,
                           cut=cut, cut_source=cut_source, project=tmp_path)



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("target", [None, 92])
def test_final_flow_passes_document_capture_intent_to_the_producer(
        tmp_path, monkeypatch, signal, inactive, target):
    pytest.importorskip("librelane")
    import flow_atpg
    import flow_dft_steps
    import flow_native_adapters

    netlist = tmp_path / "final.v"
    model = tmp_path / "cells.v"
    netlist.write_text("module core(input clk,output q); assign q=clk; endmodule\n")
    model.write_text("module UNUSED; endmodule\n")
    directory = tmp_path / "row"
    directory.mkdir()
    chain = {"scan_enable": "se", "scan_in": "si", "scan_out": "so", "clock": "clk"}
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
        lambda project: (chain, {"signal": signal, "shift_value": inactive}))
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)
    monkeypatch.setattr(flow_atpg, "declared_stuck_at_checks", lambda project:
        [] if target is None else [{"missing": False, "limit": {"min": target}}])
    calls = []

    def unavailable(commands, argv, **kwargs):
        calls.append(list(map(str, argv)))
        return subprocess.CompletedProcess(argv, 2)

    monkeypatch.setattr(flow_native_adapters.Commands, "run", unavailable)
    result = flow_atpg.stuck_at(tmp_path, directory, state={"nl": str(netlist)},
        config={"CLOCK_PORT": "clk", "CELL_VERILOG_MODELS": [str(model)]})
    assert len(calls) == 1
    argv = calls[0]
    assert _values(argv, "--capture-reset-level") == [str(inactive)]
    assert _values(argv, "--reset") == [signal]
    assert sorted(_values(argv, "--bypassing")) == ["se=0", "si=0"]
    assert ("--reset-active-low" in argv) == bool(inactive)
    assert "--fixed-input" not in argv
    assert list(map(float, _values(argv, "--min-coverage"))) == ([] if target is None else [target])
    assert ("--observe-only" in argv) == (target is None)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert "final_test_pattern_coverage" not in result["metrics"]



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("target", [None, 97])
def test_cli_forwards_capture_value_without_inventing_a_coverage_target(
        tmp_path, monkeypatch, signal, inactive, target):
    (tmp_path / "final.v").write_text("module core; endmodule\n")
    calls = []

    def unavailable(project, **kwargs):
        calls.append(kwargs)
        return 2, {"error": "native executor unavailable", "coverage_pct": 0,
                   "target_pct": kwargs["min_coverage"], "coverage_measured": False}

    monkeypatch.setattr(fault, "run_fault", unavailable)
    argv = [str(tmp_path), "--netlist", "final.v", "--clock", "clk", "--reset", signal,
            "--capture-reset-level", str(inactive), "--no-transition"]
    argv += ["--observe-only"] if target is None else ["--min-coverage", str(target)]
    assert fault.main(argv) == 2
    assert calls[0]["capture_reset_level"] == inactive
    assert calls[0]["reset"] == signal
    assert calls[0]["min_coverage"] == target
    assert calls[0]["run_transition"] is False



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("target", [None, 97])
def test_live_reset_is_fixed_during_native_generation_without_becoming_bypassed(
        tmp_path, monkeypatch, signal, inactive, target):
    fixture = _producer(tmp_path, monkeypatch, signal, inactive)
    code, report = fixture.run(capture_reset_level=inactive, min_coverage=target)
    assert code != 0 and report["coverage_measured"] is False
    assert len(fixture.commands) == 1
    argv = fixture.commands[0]
    assert _values(argv, "--fixed-input") == [f"{signal}={inactive}"]
    assert _values(argv, "--reset") == [fault._ATPG_NO_RESET_BYPASS]
    assert sorted(_values(argv, "--bypassing")) == ["se=0", "si=0"]
    assert list(map(float, _values(argv, "-m"))) == ([] if target is None else [target])
    assert fixture.cut.read_text() == fixture.cut_source



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("mode", ["normal", "async"])
def test_absent_capture_request_adds_no_new_native_input_controls(
        tmp_path, monkeypatch, signal, inactive, mode):
    fixture = _producer(tmp_path, monkeypatch, signal, inactive, mode)
    code, report = fixture.run()
    assert code != 0 and report["coverage_measured"] is False
    argv = fixture.commands[0]
    assert "--fixed-input" not in argv
    assert sorted(_values(argv, "--bypassing")) == ["se=0", "si=0"]
    assert "-m" not in argv



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("mode", ["async"])
def test_removed_async_reset_keeps_its_original_native_bypass(
        tmp_path, monkeypatch, signal, inactive, mode):
    fixture = _producer(tmp_path, monkeypatch, signal, inactive, mode)
    code, report = fixture.run(capture_reset_level=inactive)
    assert code != 0 and report["coverage_measured"] is False
    argv = fixture.commands[0]
    assert _values(argv, "--reset") == [signal]
    assert ("--reset-active-low" in argv) == bool(inactive)
    assert "--fixed-input" not in argv
    assert sorted(_values(argv, "--bypassing")) == ["se=0", "si=0"]



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("mode", ["normal", "async"])
def test_generation_carries_capture_controls_to_recovery_without_dropping_a_normal_pi(
        tmp_path, monkeypatch, signal, inactive, mode):
    fixture = _producer(tmp_path, monkeypatch, signal, inactive, mode, recovery=True)
    code, report = fixture.run(capture_reset_level=inactive)
    assert code == 1 and report["stuck_at_ge_target"] is False
    assert len(fixture.requests) == 1
    request = fixture.requests[0]
    expected_fixed = {signal: inactive} if mode == "normal" else {}
    assert request["fixed_inputs"] == expected_fixed
    expected_bypasses = ["se=0", "si=0"]
    assert sorted(request["bypassing"]) == sorted(expected_bypasses)
    assert request["target"] == 95
    schema = json.loads((fixture.cut.parent / "tv.json").read_text())
    reset_is_normal = signal in {port["name"] for port in schema["inputs"]}
    assert reset_is_normal == (mode == "normal")
    assert fixture.cut.read_text() == fixture.cut_source



def _recovery_fixture(tmp_path, signal="hold_control", inactive=1, omit_reset=False):
    project = tmp_path / "project"
    project.mkdir()
    (project / "cut.v").write_text(f"module core(clk,{signal},d,f0,se,si,y);\n"
        f"input clk;\ninput {signal};\ninput d;\ninput f0;\ninput se;\ninput si;\noutput y;\n"
        f"assign y=({signal} & d)^f0;\nendmodule\n")
    port = lambda name, direction: {"name": name, "from": 0, "to": 0, "polarity": direction}
    names = ([] if omit_reset else [signal]) + ["d", "f0"]
    (project / "tv.json").write_text(json.dumps({"inputs": [port(name, "input") for name in names],
        "outputs": [port("y", "output")], "coverageList": [{"vector": [
            ["+", inactive if name == signal else 0] for name in names]}]}))
    (project / "coverage.yml").write_text(yaml.safe_dump({"faultPoints": ["y"],
        "sa0Covered": [], "sa1Covered": ["y"], "ratio": .5}))
    return project



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("fixed", [False, True])
def test_recovery_keeps_normal_pi_schema_with_and_without_requested_fixed_value(
        tmp_path, signal, inactive, fixed):
    project = _recovery_fixture(tmp_path, signal, inactive)
    originals = {name: (project / name).read_bytes() for name in ("cut.v", "tv.json", "coverage.yml")}
    calls = []

    def execute(argv):
        calls.append(argv[0])
        if len(calls) == 1:
            words = shlex.split(argv[0])
            script = Path(words[words.index("-s") + 1])
            text = script.read_text()
            assert (f"-set {signal} {inactive}" in text) == fixed
            assert "-set se 0" in text and "-set si 0" in text
            (script.parent / "vector_0000.json").write_text(json.dumps({"signal": [
                {"name": signal, "wave": f"{inactive if fixed else 1 - inactive}4"},
                {"name": "d", "wave": "14"},
                {"name": "f0", "wave": "04"}, {"name": "se", "wave": "04"},
                {"name": "si", "wave": "04"}]}))
            return 0, "unit SAT transport fixture", ""
        words = shlex.split(argv[0])
        start = words.index("fault")
        native = words[start:]
        assert _values(native, "--fixed-input") == ([f"{signal}={inactive}"] if fixed else [])
        assert sorted(_values(native, "--bypassing")) == ["se=0", "si=0"]
        assert list(map(float, _values(native, "-m"))) == [95]
        assert "--iterating-upon" not in native
        return 1, "unit executor: native regrade unavailable", ""

    options = {"fixed_inputs": {signal: inactive}} if fixed else {}
    result = activation.recover(project, cut_rel="cut.v", tv_rel="tv.json",
        coverage_rel="coverage.yml", liberty="cells.lib", cell_model="cells.v", clock="clk",
        target=95, bypassing=["se=0", "si=0"],
        execute=execute, mounted_root=str(project), **options)
    assert len(calls) == 2
    assert result["verdict"] == "UNMEASURED"
    transport = (Path(result["work_dir"]) / "patterns.test").read_text().splitlines()
    assert len(transport) == 2
    reset_values = {line.split(": ")[1][0] for line in transport}
    assert reset_values == ({str(inactive)} if fixed else {"0", "1"})
    assert all(len(line.split(": ")[1]) == 3 for line in transport)
    assert all((project / name).read_bytes() == content for name, content in originals.items())



@pytest.mark.parametrize("fixed,omit_reset", [
    ({"ghost": 1}, False), ({"clk": 0}, False), ({"se": 1}, False),
    ({"hold_control": 1}, True),
])
def test_recovery_refuses_controls_that_cannot_preserve_the_normal_input_schema(
        tmp_path, fixed, omit_reset):
    project = _recovery_fixture(tmp_path, omit_reset=omit_reset)
    calls = []
    with pytest.raises(ValueError):
        activation.recover(project, cut_rel="cut.v", tv_rel="tv.json",
            coverage_rel="coverage.yml", liberty="cells.lib", cell_model="cells.v", clock="clk",
            target=95, bypassing=["se=0", "si=0"], fixed_inputs=fixed,
            execute=lambda argv: calls.append(argv), mounted_root=str(project))
    assert calls == []



@pytest.mark.parametrize("signal,inactive", RESET_CASES)
@pytest.mark.parametrize("capture", [False, True])
def test_absent_reset_stays_unfixed_when_existing_classifier_returns_sentinel(
        tmp_path, monkeypatch, signal, inactive, capture):
    fixture = _producer(tmp_path, monkeypatch, signal, inactive, "absent")
    options = {"capture_reset_level": inactive} if capture else {}
    code, report = fixture.run(**options)
    assert code != 0 and report["coverage_measured"] is False
    argv = fixture.commands[0]
    assert _values(argv, "--reset") == [fault._ATPG_NO_RESET_BYPASS]
    assert "--fixed-input" not in argv
    assert sorted(_values(argv, "--bypassing")) == ["se=0", "si=0"]
