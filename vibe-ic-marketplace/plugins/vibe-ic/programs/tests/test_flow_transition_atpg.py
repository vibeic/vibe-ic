"""Transition ATPG uses native views and grades the requested population."""
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import transition_fault_atpg_run as tdf


def _stub_sat_batches(project, command, answer, stop_after=None):
    batches = []
    for script, output in re.findall(r"(?m)^yosys /work/(\S+) > /work/(\S+) 2>&1 &$", command):
        text = (project / script).read_text()
        faults = re.findall(r"log VIBEICTDF (\S+) (STR|STF)", text)
        count = min(stop_after, len(faults) - 1) if stop_after is not None and not batches else len(faults)
        log = [tdf._SETUP_MARKER]
        for net, kind in faults[:count]:
            log.extend([f"VIBEICTDF {net} {kind}", answer])
        (project / output).write_text("\n".join([*log, tdf._END_MARKER, ""]))
        batches.append(faults)
    return batches


@pytest.mark.parametrize("code,coverage,expected", [(0, 95, "PASS"), (1, 80, "FAIL"),
                                                  (2, None, "NOT_MEASURED"),
                                                  (0, None, "NOT_MEASURED"),
                                                  (0, float("nan"), "NOT_MEASURED")])
def test_selected_transition_adapter_reads_native_coverage(tmp_path, monkeypatch, code, coverage, expected):
    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        assert "--netlist" in argv and "--liberty" in argv
        assert "--observe-only" in argv
        assert argv[argv.index("--max-faults") + 1] == "0"  # every transition fault, no sample
        report = Path(argv[argv.index("--json") + 1])
        data = {"verdict": "NOT_MEASURED" if code == 2 else "FAIL" if code else "PASS",
                "tdf_faults_total": 10, "tdf_faults_graded": 10}
        if coverage is not None:
            data.update(tdf_test_coverage_pct=coverage, tdf_fault_coverage_pct=50)
        report.write_text(json.dumps(data))
        self.records.append({"exit_code": code, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "early_transition_atpg")
    result = adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(tmp_path / "native.v")}, config={"CLOCK_PORT": "clk", "CLOCK_PERIOD": 20,
        "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom", "LIB": {"*": [str(tmp_path / "native.lib")]}})
    native = engine.ToolResult(**result)
    checks = engine.measure([{**row["observations"][0], "limit": {"min": 90}}],
                             native.metrics, {}, {"early_atpg": True})
    assert engine.evaluate(native, checks) == expected
    if expected != "NOT_MEASURED":
        assert native.metrics["early_fault_coverage"] == coverage
        assert native.metrics["tdf_fault_coverage_pct"] == 50


@pytest.mark.parametrize("total,graded,expected", [
    (10, 10, "PASS"), (10, 4, "NOT_MEASURED"),
    (0, 0, "NOT_MEASURED"), (10, None, "NOT_MEASURED"),
])
def test_transition_row_requires_complete_native_fault_population(
        tmp_path, monkeypatch, total, graded, expected):
    import flow_atpg

    monkeypatch.setattr(flow_atpg, "_capture_controls", lambda *args: {})

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        report = Path(argv[argv.index("--json") + 1])
        report.write_text(json.dumps({"verdict": "PASS", "tdf_test_coverage_pct": 100,
                                      "tdf_faults_total": total, "tdf_faults_graded": graded}))
        self.records.append({"exit_code": 0, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "early_transition_atpg")
    result = adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(tmp_path / "native.v")}, config={"CLOCK_PORT": "clk", "CLOCK_PERIOD": 20,
        "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom", "LIB": {"*": [str(tmp_path / "native.lib")]}})
    native = engine.ToolResult(**result)
    assert engine.evaluate(native, []) == expected
    assert native.metrics["tdf_test_coverage_pct"] == 100
    assert ("early_fault_coverage" in native.metrics) == (expected == "PASS")


@pytest.mark.parametrize("body,expected", [
    ('{"verdict":"PASS","tdf_test_coverage_pct":100,"tdf_faults_total":10,"tdf_faults_graded":10}', "PASS"),
    ('{"verdict":"PASS","tdf_test_coverage_pct":100,', "NOT_MEASURED"),
    ('[]', "NOT_MEASURED"),
])
def test_early_transition_requires_a_readable_native_report(tmp_path, monkeypatch, body, expected):
    import flow_atpg

    monkeypatch.setattr(flow_atpg, "_capture_controls", lambda *args: {})

    def run(self, argv, **kwargs):
        report = Path(argv[argv.index("--json") + 1])
        report.write_text(body)
        self.records.append({"exit_code": 0, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "early_transition_atpg")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(tmp_path / "native.v")}, config={"CLOCK_PORT": "clk", "CLOCK_PERIOD": 20,
        "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom", "LIB": {"*": [str(tmp_path / "native.lib")]}}))
    assert engine.evaluate(native, []) == expected
    assert (tmp_path / "reports/phase2/dft/transition_coverage.json").exists() == (expected == "PASS")


@pytest.mark.parametrize("maximum,stop_after,floor,grade,native_code,expected", [
    (0, None, 90, "DET", 0, "PASS"), (2, None, 90, "DET", 0, "PASS"),
    (0, 1, 90, "DET", 0, "NOT_MEASURED"),
    (0, None, None, "ABORT", 0, "PASS"), (0, None, 90, "ABORT", 0, "FAIL"),
    (0, None, None, "RED", 0, "NOT_MEASURED"),
    (0, None, None, "DET", 1, "ERROR"),
])
def test_fault_request_is_not_reduced_to_a_time_budget(tmp_path, monkeypatch, maximum, stop_after, floor, grade, native_code, expected):
    flat = ("module core(d,f0,q,\\f0.d );\ninput d;\ninput f0;\noutput q;\noutput \\f0.d ;\n"
            "wire n0;\nwire n1;\nwire n2;\nassign n0=d&f0;\nassign n1=d|f0;\nassign n2=d^f0;\n"
            "assign q=f0;\nassign \\f0.d =d;\nendmodule\n")
    native_module = {
        "ports": {"d": {"bits": [2]}, "f0": {"bits": [3]},
                  "q": {"bits": [3]}, "f0.d": {"bits": [2]}},
        "cells": {f"gate{index}": {"port_directions": {"A": "input", "B": "input", "Y": "output"},
                                     "connections": {"A": [2], "B": [3], "Y": [index + 4]}}
                  for index in range(3)},
        "netnames": {f"n{index}": {"bits": [index + 4]} for index in range(3)},
    }
    (tmp_path / "mapped.v").write_text("module core;endmodule\n")
    monkeypatch.setattr(tdf, "_ensure_cut", lambda *a, **k: (True, "native cut"))
    monkeypatch.setattr(tdf, "_selected_sequential_cells", lambda *a, **k: (None, "test library"))
    monkeypatch.setattr(tdf, "_detect_sat_solver", lambda *a, **k: "")

    def flatten(project, cut, liberty, top, output, *args, **kwargs):
        path = project / output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(flat)
        return True, "native flatten"

    batches = []
    inventories = []

    def run(project, command, **kwargs):
        if "\n" not in command:
            text = (project / command.split("/work/", 1)[1]).read_text()
            destination = re.search(r"(?m)^write_json (.+)$", text).group(1)
            destination = tdf._CE.localise_mounted_paths(destination, [("/work", str(project))])
            Path(destination).write_text(json.dumps({"modules": {"core": native_module}}))
            inventories.append(destination)
            return 0, "native bit inventory", ""
        answer = {"DET": "SAT proof finished - model found: FAIL!",
                  "RED": "SAT proof finished - no model found: SUCCESS!",
                  "ABORT": "Timeout reached while solving."}[grade]
        batches.extend(_stub_sat_batches(project, command, answer, stop_after))
        return native_code, "", ""

    monkeypatch.setattr(tdf, "_gate_levelise", flatten)
    monkeypatch.setattr(tdf, "_run_in_docker", run)
    requested = [(f"n{index}", kind) for index in range(3) for kind in ("STR", "STF")]
    if maximum:
        requested = requested[::3]
    for cpus in (1, 4):
        batches.clear()
        inventories.clear()
        monkeypatch.setattr(adapters, "container_cpus", lambda **kwargs: cpus)
        code, report = tdf.run_tdf_atpg(tmp_path, "mapped.v", "cut.v", "native.lib",
                                       "core", "clk", None, floor, maximum, None)
        assert report["verdict"] == expected
        assert code == {"PASS": 0, "FAIL": 1, "ERROR": 1, "NOT_MEASURED": 2}[expected]
        assert report["tdf_faults_total"] == 6
        assert len(inventories) == 1
        assert len(batches) == min(cpus, len(requested))
        assert [identity for batch in batches for identity in batch] == requested
        if stop_after is not None or native_code:
            assert "tdf_test_coverage_pct" not in report
        else:
            assert report["tdf_faults_graded"] == len(requested)
            assert report["ge_floor"] == (None if floor is None else grade == "DET")
            if grade == "DET":
                models = report["native_two_pattern_models"]["missing_models"]
                assert [(model["net"], model["kind"]) for model in models] == requested
                assert [Path(model["path"]).name for model in models] == [
                    f"{index:06d}.json" for index in range(len(requested))]


@pytest.mark.parametrize("failure", ["missing", "malformed", "wrong_top", "native_nonzero"])
def test_native_fault_inventory_failure_never_reaches_the_sat_batch(tmp_path, monkeypatch, failure):
    flat = ("module core(d,f0,q,\\f0.d );\ninput d;\ninput f0;\noutput q;\noutput \\f0.d ;\n"
            "wire n;\nassign n=d&f0;\nassign q=~n;\nassign \\f0.d =d;\nendmodule\n")
    (tmp_path / "mapped.v").write_text("module core;endmodule\n")
    monkeypatch.setattr(tdf, "_ensure_cut", lambda *args, **kwargs: (True, "native cut"))
    monkeypatch.setattr(tdf, "_selected_sequential_cells", lambda *args, **kwargs: (None, "test library"))

    def flatten(project, cut, liberty, top, output, *args, **kwargs):
        path = project / output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(flat)
        return True, "native flatten"

    commands = []

    def run(project, command, **kwargs):
        script = project / command.split("/work/", 1)[1]
        text = script.read_text()
        assert "write_json" in text, "Fault inventory failure reached the SAT batch"
        commands.append(text)
        import re
        destination = re.search(r"(?m)^write_json (.+)$", text).group(1)
        destination = Path(tdf._CE.localise_mounted_paths(destination, [("/work", str(project))]))
        if failure == "malformed":
            destination.write_text("{")
        elif failure == "wrong_top":
            destination.write_text('{"modules":{"other":{}}}')
        elif failure == "native_nonzero":
            destination.write_text('{"modules":{"core":{}}}')
        return (1 if failure == "native_nonzero" else 0), "native inventory diagnostic", ""

    monkeypatch.setattr(tdf, "_gate_levelise", flatten)
    monkeypatch.setattr(tdf, "_run_in_docker", run)
    code, report = tdf.run_tdf_atpg(tmp_path, "mapped.v", "cut.v", "native.lib",
                                   "core", "clk", None, None, 0, None)
    assert code == 1 and report["verdict"] == "ERROR"
    assert "tdf_faults_total" not in report
    assert "tdf_fault_coverage_pct" not in report and "tdf_test_coverage_pct" not in report
    assert len(commands) == 1
    assert len(list((tmp_path / "phase2/stage2/dft/tdf").glob("sites-*/native.log"))) == 1


def test_generated_script_uses_local_files_in_native_yosys(tmp_path, monkeypatch):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    (tmp_path / "cut.v").write_text("module core(input a,output y);BUF cell0(.A(a),.Y(y));endmodule\n")
    library = tmp_path / "native.lib"
    library.write_text('library(unit){cell(BUF){area:1;pin(A){direction:input;}pin(Y){direction:output;function:"A";}}}')
    monkeypatch.setattr(tdf._CE, "no_container_route", lambda: True)

    def run(project, command, **kwargs):
        command = tdf._CE.localise_mounted_paths(command, [("/work", str(project))])
        process = subprocess.run(shlex.split(command), cwd=tmp_path, capture_output=True, text=True)
        return process.returncode, process.stdout, process.stderr

    monkeypatch.setattr(tdf, "_run_in_docker", run)
    okay, detail = tdf._gate_levelise(tmp_path, "cut.v", str(library), "core", "flat.v", None, 1800)
    assert okay, detail
    assert (tmp_path / "flat.v").is_file()


def test_an_escaped_bit_named_net_is_spelt_as_yosys_names_the_flat_wire():
    """`fb.\\c[0]` stops the whole SAT batch with a parse error; the flat wire is `\\fb.c[0]`."""
    batch = tdf._build_batch_script("flat.v", "miter.v", "core",
                                     [("\\c[0]", "STR", "1'b0", "1'b0"), ("n1", "STF", "1'b1", "1'b1")], [], "")
    script = batch.script
    assert "-set fb.c[0] 1'b0 -set f1.c[0] 1'b0" in script
    assert "fb.\\c[0]" not in script and "f1.\\c[0]" not in script
    assert list(batch.selection_files.values()) == ["miter/fb.c[0]\n", "miter/fb.n1\n"]
    assert "log VIBEICTDF c[0] STR" in script and "-set fb.n1 1'b1 -set f1.n1 1'b1" in script


def test_final_transition_generation_uses_final_view_without_replacing_early_coverage(tmp_path, monkeypatch):
    import flow_atpg
    early = tmp_path / "reports/phase2/dft/transition_coverage.json"
    early.parent.mkdir(parents=True)
    early.write_text('{"netlist":"early.v","tdf_test_coverage_pct":99}\n')
    original = early.read_bytes()
    folder = tmp_path / "final-models"
    folder.mkdir()
    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        assert argv[argv.index("--netlist") + 1] == "final.v"
        assert argv[argv.index("--cut-netlist") + 1] == "final-models/cut_netlist.v"
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps({
            "verdict": "PASS", "netlist": "final.v", "tdf_test_coverage_pct":100}))
        self.records.append({"exit_code": 0, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(adapters.Commands, "run", run)
    result = flow_atpg.transition(tmp_path, folder, state={"nl": str(tmp_path / "final.v")},
        config={"CLOCK_PORT":"clk", "DESIGN_NAME":"core", "LIB":{"*":["native.lib"]}},
        canonical_report=False)
    assert result["native_steps"][0]["status"] == "PASS"
    assert early.read_bytes() == original
    assert json.loads((folder / "transition_fault_atpg_run.json").read_text())["netlist"] == "final.v"


def test_models_carry_the_row_cut_from_a_native_work_directory_outside_the_project(tmp_path, monkeypatch):
    # spm-dft row 35 (fix/sdd-row35-cut replay): the row's cut sits in its native work directory,
    # outside the project, so the recorded "../../work/project/reports/native/..." cut was refused
    # by the two-pattern replay ("names an unusable native cut view").
    import os
    import atpg_pattern_replay as replay

    project = tmp_path / "scratch/project"
    row = tmp_path / "work/project/reports/native/run/small_delay_defect_atpg/native_x/transition/atpg"
    row.mkdir(parents=True)
    project.mkdir(parents=True)
    (project / "mapped.v").write_text("module core;endmodule\n")
    (row / "cut_netlist.v").write_text("ROW CUT\n")
    (project / "phase2/stage2/dft").mkdir(parents=True)
    (project / "phase2/stage2/dft/cut_netlist.v").write_text("CANONICAL CUT\n")
    cut_rel = os.path.relpath(row / "cut_netlist.v", project)
    assert ".." in Path(cut_rel).parts
    flat = ("module core(d,f0,q,\\f0.d );\ninput d;\ninput f0;\noutput q;\noutput \\f0.d ;\n"
            "wire n0;\nassign n0=d&f0;\nassign q=f0;\nassign \\f0.d =d;\nendmodule\n")
    native_module = {
        "ports": {"d": {"bits": [2]}, "f0": {"bits": [3]}, "q": {"bits": [3]}, "f0.d": {"bits": [2]}},
        "cells": {"gate0": {"port_directions": {"A": "input", "B": "input", "Y": "output"},
                            "connections": {"A": [2], "B": [3], "Y": [4]}}},
        "netnames": {"n0": {"bits": [4]}},
    }
    monkeypatch.setattr(tdf, "_ensure_cut", lambda *a, **k: (True, "native cut"))
    monkeypatch.setattr(tdf, "_selected_sequential_cells", lambda *a, **k: (None, "test library"))
    monkeypatch.setattr(tdf, "_detect_sat_solver", lambda *a, **k: "")

    def flatten(project, cut, liberty, top, output, *args, **kwargs):
        (project / output).parent.mkdir(parents=True, exist_ok=True)
        (project / output).write_text(flat)
        return True, "native flatten"

    def run(project, command, **kwargs):
        if "\n" not in command:
            text = (project / command.split("/work/", 1)[1]).read_text()
            destination = re.search(r"(?m)^write_json (.+)$", text).group(1)
            destination = tdf._CE.localise_mounted_paths(destination, [("/work", str(project))])
            Path(destination).write_text(json.dumps({"modules": {"core": native_module}}))
            return 0, "native bit inventory", ""
        _stub_sat_batches(project, command, "SAT proof finished - model found: FAIL!")
        return 0, "", ""

    monkeypatch.setattr(tdf, "_gate_levelise", flatten)
    monkeypatch.setattr(tdf, "_run_in_docker", run)
    code, report = tdf.run_tdf_atpg(project, "mapped.v", cut_rel, "native.lib",
                                   "core", "clk", None, None, 0, None)
    models = report["native_two_pattern_models"]
    recorded = Path(models["cut_netlist"])
    assert not recorded.is_absolute() and ".." not in recorded.parts
    assert (project / recorded).read_text() == "ROW CUT\n"
    shutil.rmtree(tmp_path / "work")  # the row's work directory need not survive
    read = []

    def parse(text):
        read.append(text)
        raise RuntimeError("cut read")
    monkeypatch.setattr(tdf, "parse_cut_ports", parse)
    with pytest.raises(RuntimeError, match="cut read"):
        replay._two_pattern_vectors(project, None, {**models, "models": [{"path": "m.json"}], "missing_models": []})
    assert read == ["ROW CUT\n"]
