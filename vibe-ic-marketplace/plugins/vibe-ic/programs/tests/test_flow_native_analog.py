from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import analog_native_flow
import flow_native_analog as analog
from flow_native_adapters import Commands


def project_at(tmp_path, specs=None):
    project = tmp_path / "project"
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": [
        {"name": "unit", "type": "ldo", "spec": {"specs": specs or [{"name": "Vout", "min": 1.1, "max": 1.3}]}}
    ]}))
    return project


class CapturedCommands(Commands):
    def __init__(self, directory, report=None):
        super().__init__(directory)
        self.calls = []
        self.report = report

    def run(self, argv, cwd=None, *, input_text=None):
        self.calls.append((list(argv), cwd, input_text))
        log = self.directory / f"command_{len(self.records) + 1}.log"
        log.write_text("native tool output\n")
        self.records.append({"command": list(argv), "exit_code": 0, "log": str(log)})
        if self.report is not None and "--json" in argv:
            Path(argv[argv.index("--json") + 1]).write_text(json.dumps(self.report))
        elif self.report is not None and "-c" in argv:
            Path(argv[-1]).write_text(json.dumps(self.report))
        return subprocess.CompletedProcess(argv, 0, "native tool output", "")


@pytest.mark.parametrize("step", analog.ANALOG_STEPS[:-1])
def test_each_analog_connection_calls_existing_native_dispatch(tmp_path, monkeypatch, step):
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    calls = []

    def dispatch(selected, current_project, block, options, run):
        calls.append((selected, current_project, block, options))
        execution = run("@ngspice", ["-b", "unit.sp"], cwd=project)
        return {"status": "PASS", "detail": "native number", "executions": [execution],
                "metrics": {"output_voltage": 1.2}, "outputs": []}

    monkeypatch.setattr(analog_native_flow, "_dispatch", dispatch)
    commands = CapturedCommands(output)
    result = analog.execute(project, output, {"step": next(name for name, native in analog.NATIVE_STEPS.items() if native == step)}, commands)
    assert result["ran"] is True
    assert result["metrics"]["output_voltage"] == 1.2
    assert result["native_steps"][0]["status"] == "PASS"
    assert commands.calls[0][0] == ["ngspice", "-b", "unit.sp"]
    selected, current_project, block, options = calls[0]
    assert (selected, current_project, block["name"]) == (step, project, "unit")
    assert (options["transport"], options["container"], options["image"]) == ("HOST", "", "")
    assert not (project / "phase3/analog/analog_block_list.json").exists()


@pytest.mark.parametrize("grant, cpus", [(4, 8), (16, 16), (1, 8)])
def test_native_points_run_side_by_side_on_the_whole_cpu_grant(tmp_path, monkeypatch, grant, cpus):
    """Each held-input/PVT point is one single-threaded ngspice: the ADC ENOB series ran its
    56 points one at a time (workers 1) while the job held 4 CPUs."""
    import flow_native_adapters as adapters
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    seen = []

    def dispatch(selected, current_project, block, options, run):
        seen.append(options)
        return {"status": "PASS", "detail": "native number", "executions": [run("@ngspice", ["-b", "u.sp"], cwd=project)],
                "metrics": {}, "outputs": []}

    monkeypatch.setattr(analog_native_flow, "_dispatch", dispatch)
    monkeypatch.setattr(adapters, "container_cpus", lambda thread_budget=True: 1 if thread_budget else grant)
    analog.execute(project, output, {"step": next(iter(analog.NATIVE_STEPS))}, CapturedCommands(output))
    assert (seen[0]["workers"], seen[0]["cpus"]) == (grant, cpus)


def test_bridge_runs_python_producer_and_preserves_outputs_and_stdin(tmp_path):
    commands = CapturedCommands(tmp_path)
    missing = tmp_path / "missing.json"
    result = analog.command_bridge(commands, tmp_path)(
        "analog_native_sim.py", ["run"], outputs=[missing], input_text="native input")
    assert commands.calls[0][0][1] == str(analog.HERE / "analog_native_sim.py")
    assert commands.calls[0][2] == "native input"
    assert result["returncode"] == 0
    assert result["stdout"] == "native tool output"
    assert result["missing_outputs"] == [str(missing)]


def test_missing_executable_does_not_claim_a_tool_ran(tmp_path, monkeypatch):
    commands = Commands(tmp_path)
    monkeypatch.setattr(commands, "run", lambda *args, **kwargs: None)
    result = analog.command_bridge(commands, tmp_path)("@ngspice", ["-b", "unit.sp"])
    assert result["returncode"] == 127
    assert result["log"] is None
    assert "ngspice" in result["stderr"]
    assert commands.result()["ran"] is False


@pytest.mark.parametrize("status", ["PASS", "FAIL", "NOT_MEASURED"])
def test_method_result_owns_its_exit_code_after_partial_series(tmp_path, monkeypatch, status):
    from flow_engine import ToolResult, evaluate
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    commands = Commands(output)

    def dispatch(*args):
        commands.records.append({"command": ["partial-series"], "exit_code": 2, "log": "partial.log"})
        return {"status": status, "native_ran": True}

    monkeypatch.setattr(analog_native_flow, "_dispatch", dispatch)
    result = analog.execute(project, output, {"step": "analog_measurement_testbench"}, commands)
    assert evaluate(ToolResult(**result), []) == status


@pytest.mark.parametrize("program,arguments", [
    ("@ngspice", ["-b", "unit.sp"]),
    ("@env", ["MEASUREMENT_INPUT=unit", "ngspice", "-b", "unit.sp"]),
])
def test_bridge_uses_existing_pdk_startup_for_ngspice(tmp_path, monkeypatch, program, arguments):
    init_dir = tmp_path / "runtime-startup"
    init_dir.mkdir()
    init = init_dir / ".spiceinit"
    init.write_text("* runtime PDK startup\n")
    environment = {"SPICE_USERINIT_DIR": str(init_dir), "PDK": "selected_technology"}
    calls = []

    def startup(project, cwd, image):
        calls.append((project, cwd, image))
        return environment, {"path": str(init)}

    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "declared-runtime")
    monkeypatch.setattr(analog_native_flow, "_local_ngspice_startup", startup)
    commands = CapturedCommands(tmp_path)
    result = analog.command_bridge(commands, tmp_path)(program, arguments, cwd=tmp_path)
    assert calls == [(tmp_path, tmp_path, "declared-runtime")]
    command = commands.calls[0][0]
    assert command[:3] == ["env", "SPICE_USERINIT_DIR=" + str(init_dir), "PDK=selected_technology"]
    assert command[3:] == [program[1:], *arguments]
    assert result["native_init"] == {"path": str(init)}
    assert result["native_environment"] == environment


def test_native_state_branch_preserves_exit_code_and_tool_results(tmp_path, monkeypatch):
    project = project_at(tmp_path)
    output = tmp_path / 'output'
    output.mkdir()
    native = {'name': 'Magic.RCX', 'ran': True, 'exit_code': 17, 'status': 'FAIL'}
    monkeypatch.setattr(analog, '_branch', lambda *args: {
        'status': 'FAIL', 'detail': 'native extraction failed', 'native_ran': True,
        'exit_code': 17, 'native_steps': [native], 'tool_seconds': 2.5,
        'metrics': {'native_errors': 3}})
    result = analog.execute(project, output, {'step': 'candidate_parasitic_extraction'}, Commands(output))
    assert result['exit_code'] == 17
    assert native in result['native_steps']
    assert result['metrics']['native_errors'] == 3
    assert result['tool_seconds'] == 2.5


def test_a03_preserves_exact_native_unsupported_reason(tmp_path):
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    result = analog.execute(project, output, {"step": next(name for name, native in analog.NATIVE_STEPS.items() if native == "A03")}, Commands(output))
    assert result["ran"] is False
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert result["detail"] == "A03_TESTABILITY_IMPLEMENTATION_ABSENT: applicability is undeclared"


def test_a06_without_a_native_command_does_not_become_pass(tmp_path, monkeypatch):
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(analog_native_flow, "_dispatch", lambda *args: {
        "status": "PASS", "detail": "testbench already covers measurements", "metrics": {}})
    result = analog.execute(project, output, {"step": next(name for name, native in analog.NATIVE_STEPS.items() if native == "A06")}, Commands(output))
    assert result["ran"] is False
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"


def test_plain_previous_native_output_is_available_to_dependent_steps(tmp_path):
    project = project_at(tmp_path)
    report = project / "reports/native/nominal/analog_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"blocks": [{"step": "A07", "block": "unit", "status": "PASS"}]}))
    published = project / "steps/analog_pre_layout_nominal_performance/result.json"
    published.parent.mkdir(parents=True)

    for step in ("analog_pre_layout_pvt_and_operating_range", "analog_pre_layout_statistics"):
        output = tmp_path / step
        published.write_text(json.dumps({"reports": [str(report)]}))
        result = analog.execute(project, output, {"step": step}, Commands(output))
        assert "nominal A07 has not passed" not in result["detail"]

        published.write_text(json.dumps({"reports": []}))
        result = analog.execute(project, output, {"step": step}, Commands(output))
        assert result["native_steps"][0]["status"] == "NOT_MEASURED"
        assert "nominal A07 has not passed" in result["detail"]


def test_previous_op_follows_current_public_step_report_not_newer_history(tmp_path):
    project = project_at(tmp_path)
    current = project / "reports/native/current/analog_results.json"
    history = project / "reports/native/newer-history/analog_results.json"
    for path, value in ((current, 1.2), (history, 1.5)):
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"blocks": [{"step": "A05", "block": "unit", "status": "PASS",
            "metrics": {"op_measurements": {"vout": value}}}]}))
    step = project / "steps/analog_netlist_and_sizing/result.json"
    step.parent.mkdir(parents=True)
    step.write_text(json.dumps({"status": "PASS", "tool_ran": True, "reports": [str(current)]}))
    assert analog._previous_results(project)["A05"]["unit"]["metrics"]["op_measurements"] == {"vout": 1.2}
    step.unlink()
    assert "A05" not in analog._previous_results(project)


@pytest.mark.parametrize("bad", ["missing", "truncated", "empty", "short", "duplicate", "foreign"])
def test_post_layout_uses_only_the_current_nominal_producer(tmp_path, bad):
    project = project_at(tmp_path)
    row = {"step": "A07", "block": "unit", "status": "PASS"}
    historical = project / "reports/native/old/analog_results.json"
    historical.parent.mkdir(parents=True)
    historical.write_text(json.dumps({"blocks": [row]}))
    report = (tmp_path / "other-project" if bad == "foreign" else project / "reports/native/new") / "analog_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"blocks": [row]}))
    step = project / "steps/analog_pre_layout_nominal_performance/result.json"
    step.parent.mkdir(parents=True)
    step.write_text(json.dumps({"reports": [str(report)]}))
    if bad != "foreign":
        assert analog._previous_results(project, current_nominal=True)["A07"]["unit"] == row
    if bad == "missing":
        step.write_text('{"reports":[]}')
    elif bad == "truncated":
        report.write_text("{")
    elif bad == "empty":
        report.write_text("")
    elif bad == "short":
        report.write_text('{"blocks":[{"step":"A07","block":"other"}]}')
    elif bad == "duplicate":
        report.write_text(json.dumps({"blocks": [row, row]}))
    assert "unit" not in analog._previous_results(project, current_nominal=True).get("A07", {})


@pytest.mark.parametrize("value,expected", [(14.01, "PASS"), (13.99, "FAIL"), (None, "NOT_MEASURED")])
def test_a19_preserves_original_resolution_limit(tmp_path, value, expected):
    project = project_at(tmp_path, [{"name": "ENOB", "min": 14, "unit": "bit"}])
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"spec_results": [{"name": "enob", "status": "PASS"}],
        "corners": [{"name": "nominal", "simulator_run": True, "enob": value}]}))
    producer = project / "steps/analog_pre_layout_pvt_and_operating_range/result.json"
    producer.parent.mkdir(parents=True)
    producer.write_text(json.dumps({"reports": [str(report)]}))
    output = tmp_path / "output"
    output.mkdir()
    result = analog.execute(project, output, {"step": next(name for name, native in analog.NATIVE_STEPS.items() if native == "A19")}, Commands(output))
    check = result["metrics"]["spec_results"][0]
    assert check["limit"] == {"min": 14}
    assert check["value"] == value
    assert check["status"] == expected
    assert result["native_steps"][0]["status"] == expected
    assert result["ran"] is (value is not None)


def test_declared_spec_checks_keep_all_corners_unknown_specs_and_missing_numbers(tmp_path):
    project = project_at(tmp_path, [{"name": "Vout", "min": 1.1, "max": 1.3},
                                    {"name": "custom settling time", "max": 2.0}])
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"corners": [
        {"name": "typical", "simulator_run": True, "vout_v": 1.2},
        {"name": "slow", "simulator_run": True, "vout_v": 1.4},
        {"name": "derived", "simulator_run": False, "vout_v": 1.2}]}))
    rows = analog.declared_spec_checks(project)
    assert len(rows) == 6
    assert [row["status"] for row in rows[:3]] == ["PASS", "FAIL", "NOT_MEASURED"]
    assert all(row["status"] == "NOT_MEASURED" for row in rows[3:])
    assert rows[2]["value"] is None
    assert rows[0]["source"] == str(project / "phase1/generated_docs/L5_ADI_SPEC.json")


@pytest.mark.parametrize("case,value,expected", [
    ("complete", 1.2, "PASS"), ("stale", 1.2, "PASS"),
    ("violation", 1.4, "FAIL"), ("missing", 1.2, "NOT_MEASURED"),
    ("damaged", None, "NOT_MEASURED"), ("zero", 1.2, "NOT_MEASURED"),
    ("short", 1.2, "NOT_MEASURED"), ("wrong_temperature", 1.2, "NOT_MEASURED"),
])
def test_declared_pvt_checks_use_the_current_native_corners(tmp_path, case, value, expected):
    import flow_engine as engine

    project = project_at(tmp_path)
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    if case == "stale":
        report.write_text("{truncated prior report")
    elif case in {"missing", "zero", "short", "damaged", "wrong_temperature"}:
        report.write_text(json.dumps({"corners": [
            {"name": "stale", "simulator_run": True, "vout_v": 1.2}]}))

    corners = [
        {"name": name, "status": "NOT_MEASURED" if case == "wrong_temperature" else "PASS",
         "execution": {"returncode": 0}, "measurements": {"vout": value}}
        for name in ("tt_27", "ss_27")]
    if case == "short":
        corners.pop()
    elif case == "zero":
        corners.clear()
    native_report = tmp_path / "analog_results.json"
    data = {"native_step": "A08", "native_executed": True, "kind": "declared_testbench",
            "total_corners": 2, "native_report": str(native_report)}
    if case != "missing":
        data["corners"] = corners
    metrics = {"unit": data}
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_pre_layout_pvt_and_operating_range")
    checks = engine.measure(row["checks"], metrics, {}, {"has_analog": True}, project)
    assert engine.evaluate(engine.ToolResult(True, 0), checks) == expected
    assert all(check["report"] == str(native_report) for check in checks)


@pytest.mark.parametrize("case,expected", [
    ("complete", "PASS"), ("old_file", "PASS"), ("low_enob", "FAIL"),
    ("absent", "NOT_MEASURED"), ("empty", "NOT_MEASURED"), ("short", "NOT_MEASURED"),
    ("duplicate", "NOT_MEASURED"), ("unmeasured", "NOT_MEASURED"), ("damaged", "NOT_MEASURED"),
    ("not_run", "NOT_MEASURED"), ("post", "NOT_MEASURED"),
    ("native_fail", "FAIL"), ("missing_grade", "NOT_MEASURED"),
])
def test_incremental_pvt_reads_only_the_executed_pre_layout_series(tmp_path, case, expected):
    import flow_engine as engine

    project = project_at(tmp_path, [{"name": "ENOB", "unit": "bit", "min": 10}])
    old = project / "phase3/analog/unit/corner_results.json"
    old.parent.mkdir(parents=True)
    old.write_text("{" if case == "old_file" else json.dumps({"corners": [
        {"name": "stale", "simulator_run": True, "enob": 11}]}))
    rows = [dict(process=p, temperature_c=27, status="PASS", measurements={"enob": 11},
                 measured_outputs=["enob"]) for p in ("tt", "ss")]
    if case == "low_enob":
        rows[1]["measurements"]["enob"] = 9
    elif case == "short":
        rows.pop()
    elif case == "duplicate":
        rows[1] = rows[0]
    elif case == "empty":
        rows.clear()
    elif case == "unmeasured":
        rows[0]["measured_outputs"] = []
    elif case == "damaged":
        rows[0]["measurements"] = None
    report = str(tmp_path / "analog_results.json")
    data = dict(native_step="A08", kind="incremental_capture", native_executed=case != "not_run",
                native_report=report, stage="POST" if case == "post" else "PRE", total_corners=2)
    if case != "absent":
        data["contexts"] = rows
    if case in ("native_fail", "missing_grade"):
        data["spec_results"] = [dict(process="tt", temperature_c=27, name="enob", status="PASS", value=11)]
        if case == "native_fail":
            rows[1].update(status="FAIL", measured_outputs=[], measurements={})
            data["spec_results"].append(dict(process="ss", temperature_c=27, name="enob", status="FAIL", value=None))
    steps = {s["name"]: s["checks"] for s in engine.read_json(engine.TABLE)["steps"]}
    checks = engine.measure(steps["analog_pre_layout_pvt_and_operating_range"], {"unit": data},
                            {}, {"has_analog": True}, project)
    assert engine.evaluate(engine.ToolResult(True, 0), checks) == expected
    assert all(c["report"] == report for c in checks)
    if case in ("native_fail", "missing_grade"):
        assert [c["status"] for c in checks] == ["PASS", expected]
        assert checks[1]["value"] is None
    if case == "complete":
        for step in ("analog_post_layout_performance", "analog_pre_layout_nominal_performance"):
            other = engine.measure(steps[step], {"unit": data}, {},
                                   {"analog_physical": True, "has_analog": True}, project)
            assert next(c for c in other if c["metric"] == "unit.ENOB")["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("unit,values,expected,value", [
    ("V", [1], "PASS", 1), ("mV", [1000], "PASS", 1000),
    ("mV", [1300, 1000], "FAIL", 1300), ("V", [1, 1.3], "FAIL", 1.3),
    ("V", [1, .7], "FAIL", .7),
    ("V", [], "NOT_MEASURED", None), ("mV", [], "NOT_MEASURED", None),
])
def test_incremental_pvt_uses_the_violating_reference_observation(tmp_path, unit, values, expected, value):
    import analog_native_sim as sim
    import flow_engine as engine

    scale = 1000 if unit == "mV" else 1
    spec = {"name": "Vref", "unit": unit, "min": .8 * scale, "max": 1.2 * scale}
    project = project_at(tmp_path, [spec])
    source = project / "spec.json"
    source.write_text(json.dumps({"specs": [spec]}))
    bindings = {"measurements": {"vref": {"analysis": "OP", "unit": unit}}}
    refs = [sim.attributed_study_measurements(source, bindings, {"vref": v})[0] for v in values]
    key = "Vref" if not values and unit == "V" else "vref"
    first = values[0] if values else scale
    status = "FAIL" if any(r["violation"] for r in refs) else "PASS"
    point = dict(process="ff", temperature_c=125)
    row = dict(**point, status=status, measurements={key: first}, measured_outputs=[key],
               reference_observations=refs)
    if values and values[-1] < spec["min"]:  # The low reference was measured before an interruption.
        row.update(measurements={}, measured_outputs=[], reference_gaps=[{"phase_index": 2}])
        first = None
    data = dict(native_step="A08", native_executed=True, stage="PRE", kind="incremental_capture",
                total_corners=9, contexts=[row], spec_results=[dict(**point, name="vref", status=status, value=first)])
    step = next(s for s in engine.read_json(engine.TABLE)["steps"]
                if s["name"] == "analog_pre_layout_pvt_and_operating_range")
    measured, missing = engine.measure(step["checks"], {"unit": data}, {}, {"has_analog": True}, project)
    assert (measured["status"], measured["value"]) == (expected, value)
    assert measured["native_unit"] == (unit if values else None)
    assert missing["status"] == "NOT_MEASURED"
    assert engine.evaluate(engine.ToolResult(True, 0), [measured, missing]) == (
        "FAIL" if expected == "FAIL" else "NOT_MEASURED")


@pytest.mark.parametrize("index", [0, -1], ids=["first", "last"])
@pytest.mark.parametrize("case,expected,value", [
    ("intact", "PASS", 1), ("unit", "NOT_MEASURED", None),
    ("truncated", "NOT_MEASURED", None), ("duplicate", "NOT_MEASURED", None),
    ("missing_phase", "NOT_MEASURED", None), ("conflict", "FAIL", None),
    ("native_unit", "NOT_MEASURED", None), ("violation_with_gap", "FAIL", 1.3),
    ("stale_pass", "FAIL", 1.3),
])
def test_incremental_pvt_reference_order(tmp_path, case, index, expected, value):
    import analog_native_sim as sim
    import flow_engine as engine

    spec = {"name": "Vref", "unit": "V", "min": .8, "max": 1.2}
    project = project_at(tmp_path, [spec])
    source = project / "spec.json"
    source.write_text(json.dumps({"specs": [spec]}))
    bindings = {"measurements": {"vref": {"analysis": "OP", "unit": "V"}}}
    good, = sim.attributed_study_measurements(source, bindings, {"vref": 1})
    refs = [dict(good, phase_index=i) for i in range(3)]
    point = dict(process="ff", temperature_c=125)
    grades = [dict(**point, name="vref", status="PASS", value=1)]
    if case == "intact":
        bindings["measurements"]["vref"]["unit"] = "mV"
        equivalent, = sim.attributed_study_measurements(source, bindings, {"vref": 1000})
        refs[index].update(equivalent)
    elif case == "unit":
        del refs[index]["unit"], refs[index]["native_unit"]
    elif case == "native_unit":
        del refs[index]["native_unit"]
    elif case == "truncated":
        refs[index] = {"phase_index": refs[index]["phase_index"]}
    elif case == "duplicate":
        refs[index] = refs[1]
    elif case == "missing_phase":
        del refs[index]["phase_index"]
    elif case == "conflict":
        grades.insert(0 if index == 0 else 1, dict(grades[0], status="FAIL"))
    elif case == "stale_pass":
        refs[index].update(value=1.3, native_value=1.3)
    elif case == "violation_with_gap":
        bad, = sim.attributed_study_measurements(source, bindings, {"vref": 1.3})
        refs[index].update(bad)
        refs[1] = None
        grades[0]["status"] = "FAIL"
    status = "FAIL" if any(g["status"] == "FAIL" for g in grades) else "PASS"
    row = dict(**point, status=status, measurements={"vref": 1},
               measured_outputs=["vref"], reference_observations=refs)
    data = dict(native_step="A08", native_executed=True, stage="PRE", kind="incremental_capture",
                total_corners=9, contexts=[row], spec_results=grades)
    step = next(s for s in engine.read_json(engine.TABLE)["steps"]
                if s["name"] == "analog_pre_layout_pvt_and_operating_range")
    measured, missing = engine.measure(step["checks"], {"unit": data}, {}, {"has_analog": True}, project)
    assert (measured["status"], measured["value"]) == (expected, value)
    assert missing["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("voltage,expected", [(1.2, "PASS"), (1.4, "FAIL")])
def test_declared_pvt_grades_real_ngspice_corner_reports(tmp_path, monkeypatch, voltage, expected):
    if not shutil.which("ngspice"):
        pytest.skip("Native ngspice is required")
    import analog_native_sim as sim
    import flow_engine as engine

    project = project_at(tmp_path)
    block = project / "phase3/analog/unit"
    block.mkdir(parents=True)
    spec = {"specs": [{"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"}]}
    (block / "spec.json").write_text(json.dumps(spec))
    library = block / "model.lib"
    library.write_text("".join(f".lib {section}\n.param source_v={voltage}\n.endl {section}\n"
                               for section in ("tt", "ss", "ff")))
    dut = block / "unit.sp"
    dut.write_text(f'.lib "{library}" tt\n.subckt unit out\nVout out 0 {{source_v}}\n.ends unit\n')
    deck = (f'PVT voltage fixture\n.include "{dut}"\nXunit out unit\nVin sweep 0 0\n'
            '.dc Vin 0 1 0.1\n.measure dc vout FIND v(out) AT=0.5\n.print dc v(out)\n.end\n')
    monkeypatch.setattr(sim, "_declared_testbench", lambda *args: (deck, {}))
    nominal = project / "reports/native/nominal/analog_results.json"
    nominal.parent.mkdir(parents=True)
    nominal.write_text(json.dumps({"blocks": [{"step": "A07", "block": "unit", "status": "PASS"}]}))
    published = project / "steps/analog_pre_layout_nominal_performance/result.json"
    published.parent.mkdir(parents=True)
    published.write_text(json.dumps({"reports": [str(nominal)]}))
    (block / "pvt_inputs.json").write_text(json.dumps({
        "pvt": {"kind": "declared_testbench", "process_sections": ["tt", "ss", "ff"]},
    }))
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_pre_layout_pvt_and_operating_range")
    directory = project / "steps" / row["name"]
    directory.mkdir(parents=True)
    native = engine.ToolResult(**analog.execute(project, directory, row["tool"], Commands(directory)))
    assert native.native_steps[-1]["status"] == expected, native.detail
    result = engine.finish_step(project, row, row["tool"], native, {}, {"has_analog": True}, elapsed=0)
    assert result["status"] == expected
    assert len(result["metrics"]) == 9
    assert {check["status"] for check in result["metrics"]} == {expected}

    if expected == "PASS":
        published.write_text(json.dumps({"reports": []}))
        retry = project / "reports/native/retry"
        commands = Commands(retry)
        native = engine.ToolResult(**analog.execute(project, retry, row["tool"], commands))
        assert not commands.records
        assert engine.evaluate(native, []) == "NOT_MEASURED"


@pytest.mark.parametrize("last, expected", [
    (None, "NOT_MEASURED"),
    ({"name": "slow", "simulator_run": True, "enob": 14.1}, "PASS"),
    ({"name": "slow", "simulator_run": True, "enob": 13.9}, "FAIL"),
])
def test_signoff_compares_the_full_reported_pvt_population(tmp_path, last, expected):
    from flow_engine import ToolResult, evaluate

    project = project_at(tmp_path, [{"name": "ENOB", "min": 14, "unit": "bit"}])
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    corners = [{"name": "nominal", "simulator_run": True, "enob": 14.1}]
    if last is not None:
        corners.append(last)
    report.write_text(json.dumps({"total_corners": 2, "corners": corners}))
    producer = project / "steps/analog_pre_layout_pvt_and_operating_range/result.json"
    producer.parent.mkdir(parents=True)
    producer.write_text(json.dumps({"reports": [str(report)]}))
    work = tmp_path / "output"
    result = analog.execute(project, work, {"step": "analog_block_signoff"}, Commands(work))
    assert evaluate(ToolResult(**result), []) == expected

def test_a06_step_publishes_block_counts_only_when_every_block_reports_them(tmp_path, monkeypatch):
    import analog_native_flow as native
    project = project_at(tmp_path)
    docs = project / "phase1/generated_docs/L5_ADI_SPEC.json"
    docs.write_text(json.dumps({"analog_blocks": [
        {"name": "one", "type": "ldo", "spec": {"specs": [{"name": "Vout", "min": 1.1, "max": 1.3}]}},
        {"name": "two", "type": "ldo", "spec": {"specs": [{"name": "Vout", "min": 1.1, "max": 1.3}]}}]}))
    reported = {"one": {"measurement_window_errors": 0, "unit_mismatches": 0},
                "two": {"measurement_window_errors": 1}}
    monkeypatch.setattr(native, "_dispatch", lambda step, project, block, options, run: {
        "status": "PASS", "detail": "", "metrics": reported[block["name"]], "native_ran": True})
    output = tmp_path / "output"
    output.mkdir()
    step = next(name for name, native_step in analog.NATIVE_STEPS.items() if native_step == "A06")
    result = analog.execute(project, output, {"step": step}, Commands(output))
    assert result["metrics"]["measurement_window_errors"] == 1
    assert "unit_mismatches" not in result["metrics"]


def test_only_bounded_measured_quantities_are_graded_other_rows_are_observed(tmp_path):
    project = project_at(tmp_path, [
        {"name": "Vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "Vin", "min": 1.6, "max": 2.0, "unit": "V"},
        {"name": "Iout", "min": 0.1, "max": 1.0, "unit": "mA"},
        {"name": "Order", "target": 2, "min": 1, "max": 3, "unit": "\u2014"},
        {"name": "converter_type", "target_raw": "incremental", "unit": "\u2014"},
        {"name": "Load/line reg", "target_raw": "best-effort", "unit": "\u2014"},
        {"name": "PSRR", "min": 40, "unit": "dB"}])
    metrics = {"unit": {"vout": 1.2, "vin": 2.5, "native_executed": True}}
    rows = {row["name"]: row for row in analog.declared_spec_checks(project, metrics=metrics)}
    assert rows["Vout"]["status"] == "PASS"
    assert rows["PSRR"]["status"] == "NOT_MEASURED"  # a bounded measured quantity still needs its number
    for name in ("Vin", "Iout", "Order", "converter_type", "Load/line reg"):
        assert rows[name]["status"] == "OBSERVED", name
        assert rows[name]["missing_document_targets"] == []
    assert rows["Vin"]["value"] == 2.5  # the native number is shown, not graded
    assert rows["Vin"]["limit"] == {"min": 1.6, "max": 2.0}  # and the document range is unchanged


def test_studies_run_at_one_extraction_style_are_graded_as_one_corner(tmp_path):
    project = project_at(tmp_path, [{"name": "Vout", "min": 1.1, "max": 1.3, "unit": "V"},
                                    {"name": "PSRR", "min": 40, "unit": "dB"}])
    def context(name, value, unit, analysis):
        return {"name": name, "label": name, "value": value, "native_value": value,
                "native_unit": unit, "analysis": analysis, "status": "PASS"}
    corners = [{"style": style, "measurements": {key: value},
                "attributed_measurements": [context(key, value, unit, analysis)]}
               for style in ("typical", "high-rc")
               for key, value, unit, analysis in (("vout", 1.2, "V", "OP"), ("psrr", 52.0, "dB", "AC"))]
    rows = analog.declared_spec_checks(project, metrics={"unit": {
        "corners": corners, "native_executed": True, "native_step": "A14"}})
    assert sorted((row["name"], row["corner"], row["status"]) for row in rows) == [
        ("PSRR", "high-rc", "PASS"), ("PSRR", "typical", "PASS"),
        ("Vout", "high-rc", "PASS"), ("Vout", "typical", "PASS")]


def test_a_context_under_another_analysis_does_not_hold_open_the_rows_own_measurement(tmp_path):
    project = project_at(tmp_path, [{"name": "Vout", "min": 1.1, "max": 1.3, "unit": "V"}])
    own = {"name": "vout", "label": "vout", "value": 1.2, "native_value": 1.2,
           "native_unit": "V", "analysis": "OP", "status": "PASS"}
    sweep_point = {"name": "vout", "label": "regulated_vout", "value": None, "native_value": 1.19,
                   "native_unit": "V", "analysis": "DC", "status": "NOT_MEASURED"}
    def rows(contexts):
        return analog.declared_spec_checks(project, metrics={"unit": {"native_executed": True,
            "native_step": "A14", "corners": [{"style": "typical", "attributed_measurements": contexts}]}})
    assert [(row["status"], row["measurement"]) for row in rows([own, sweep_point])] == [("PASS", "vout")]
    # Without the row's own measurement the other context still leaves it NOT_MEASURED.
    assert [row["status"] for row in rows([sweep_point])] == ["NOT_MEASURED"]


@pytest.mark.parametrize("name", sorted(analog.BRANCHES))
def test_each_analog_die_branch_reports_missing_native_products(tmp_path, name):
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    result = analog.execute(project, output, {"step": name}, Commands(output))
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert result["ran"] is False
    assert result["detail"]
    assert "hand-written" not in result["detail"]
    assert "unsupported native analog step" not in result["detail"]


def test_declared_spec_checks_use_this_steps_native_number_before_corner_fallback(tmp_path):
    project = project_at(tmp_path, [{"name": "Vout", "min": 0.49, "max": 0.51}])
    metrics = {"unit": {"vout": 0.5, "native_executed": True,
                         "native_report": str(tmp_path / "nominal.json")}}
    rows = analog.declared_spec_checks(project, metrics=metrics)
    assert rows[0]["value"] == 0.5
    assert rows[0]["limit"] == {"min": 0.49, "max": 0.51}
    assert rows[0]["status"] == "PASS"
    assert rows[0]["report"] == str(tmp_path / "nominal.json")
    metrics["unit"]["native_executed"] = False
    assert analog.declared_spec_checks(project, metrics=metrics)[0]["status"] == "NOT_MEASURED"


@pytest.mark.parametrize('voltage,current,status', [
    (1.2, 30e-6, 'PASS'), (1.4, 30e-6, 'FAIL'), (1.2, 60e-6, 'FAIL'),
    (1.2, None, 'NOT_MEASURED')])
def test_op_row_compares_native_expressions_to_unchanged_source_bounds(tmp_path, voltage, current, status):
    from flow_engine import measure, read_json
    project = project_at(tmp_path, [
        {'name': 'Vout', 'min': 1.1, 'max': 1.3, 'unit': 'V'},
        {'name': 'Iq', 'max': 50, 'unit': 'uA'},
        {'name': 'ENOB', 'min': 14, 'unit': 'bit'},
        {'name': 'PSRR', 'min': 40, 'unit': 'dB'}])
    values = {'vout': voltage}
    if current is not None:
        values['iq'] = current
    metrics = {'unit': {'native_step': 'A05', 'native_executed': True,
        'op_measurements': values, 'op_units': {'vout': 'V', 'iq': 'A'}}}
    table = read_json(Path(analog.__file__).parent.parent / 'flow/steps.json')
    checks = next(row['checks'] for row in table['steps'] if row['name'] == 'analog_netlist_and_sizing')
    rows = measure(checks, metrics, {}, {'has_analog': True}, project)
    assert [row['name'] for row in rows] == ['Vout', 'Iq']
    assert rows[0]['limit'] == {'min': 1.1, 'max': 1.3}
    assert rows[1]['limit'] == {'max': 50}
    if current is not None:
        assert rows[1]['value'] == pytest.approx(current * 1e6)
    observed = ('FAIL' if any(row['status'] == 'FAIL' for row in rows) else
                'NOT_MEASURED' if any(row['status'] == 'NOT_MEASURED' for row in rows) else 'PASS')
    assert observed == status


@pytest.mark.parametrize('native_step,executed', [('A05', False), ('A14', True)])
def test_op_row_does_not_borrow_later_or_unexecuted_numbers(tmp_path, native_step, executed):
    project = project_at(tmp_path)
    report = project / 'phase3/analog/unit/corner_results.json'
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({'corners': [{'simulator_run': True, 'vout_v': 1.2}]}))
    rows = analog.declared_spec_checks(project, analysis='OP', metrics={'unit': {
        'native_step': native_step, 'native_executed': executed, 'op_measurements': {'vout': 1.2}}})
    assert rows[0]['status'] == 'NOT_MEASURED'
    assert rows[0]['value'] is None


@pytest.mark.parametrize("unit,bound,expected,value", [
    ("mV", 100, "FAIL", 500), ("V", 1, "PASS", 0.5), ("unknown", 100, "NOT_MEASURED", None)])
def test_declared_spec_checks_convert_native_voltage_to_source_units(tmp_path, unit, bound, expected, value):
    project = project_at(tmp_path, [{"name": "Vout", "max": bound, "unit": unit}])
    rows = analog.declared_spec_checks(project, metrics={"unit": {"vout": 0.5, "native_executed": True}})
    assert rows[0]["status"] == expected
    assert rows[0]["value"] == value
    assert rows[0]["native_value"] == 0.5
    assert rows[0]["limit"] == {"max": bound}


def test_declared_spec_checks_convert_native_current_to_source_units(tmp_path):
    project = project_at(tmp_path, [{"name": "Iq", "max": 3, "unit": "uA"}])
    rows = analog.declared_spec_checks(project, metrics={"unit": {"iq": 5e-6, "native_executed": True}})
    assert rows[0]["status"] == "FAIL"
    assert rows[0]["value"] == pytest.approx(5.0)


def test_malformed_source_bound_does_not_disappear_beside_a_numeric_bound(tmp_path):
    project = project_at(tmp_path, [{"name": "Vout", "min": "unstated", "max": 1}])
    rows = analog.declared_spec_checks(project, metrics={"unit": {"vout": 0.5, "native_executed": True}})
    assert rows[0]["status"] == "NOT_MEASURED"
    assert rows[0]["limit"] == {"min": "unstated", "max": 1}
    assert "malformed" in rows[0]["reason"]


def test_pvt_checks_use_raw_corner_numbers_instead_of_sweep_counters(tmp_path):
    project = project_at(tmp_path)
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"pvt_grid": [{"name": "nominal", "vout_v": 1.2, "simulator_run": True}]}))
    rows = analog.declared_spec_checks(project, metrics={"unit": {
        "native_step": "A08", "native_executed": True, "total_corners": 1}})
    assert rows[0]["status"] == "PASS"
    assert rows[0]["value"] == 1.2


@pytest.mark.parametrize("execution", [
    {"simulation": {"native_execution": True}},
    {"native_measurement_study": {"analysis": "TRAN"}}])
def test_post_layout_checks_read_actual_producer_measurements(tmp_path, execution):
    project = project_at(tmp_path)
    metrics = {"unit": {"native_step": "A14", "native_executed": True,
        "corners": [{"style": "nominal", "measurements": {"vout": 1.2}, **execution}]}}
    rows = analog.declared_spec_checks(project, metrics=metrics)
    assert rows[0]["status"] == "PASS"
    assert rows[0]["value"] == 1.2


def test_d31_reports_the_actual_missing_native_input(tmp_path):
    project = project_at(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    result = analog.execute(project, output, {"step": "die_floorplan_and_macros"}, Commands(output))
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert "State" in result["detail"]
    assert "D31.json" not in result["detail"]




def test_native_pv_uses_host_tools_without_an_execution_attestation(tmp_path, monkeypatch):
    import analog_native_physical as physical
    import analog_pdk_availability as availability

    seen = []

    def resolve(*args, **kwargs):
        seen.append(kwargs)
        return {"available": False, "reason": "native PDK DRC deck absent"}

    monkeypatch.setattr(availability, "resolve_pdk", resolve)
    result = physical._pv(tmp_path, "unit", "", "", "", {})
    assert result["detail"] == "native PDK DRC deck absent"
    assert seen[0]["container"] is None


def test_native_extraction_reaches_technology_check_with_actual_inputs(tmp_path, monkeypatch):
    import analog_a7_post_layout_emit as extraction
    import analog_native_physical as physical

    block = tmp_path / "phase3/analog/unit"
    block.mkdir(parents=True)
    (block / "unit.sp").write_text(".subckt unit a b\nR1 a b 1k\n.ends unit\n")
    (block / "unit.gds").write_bytes(b"native geometry")

    def missing_technology(path):
        raise ValueError("native extraction technology is absent")

    monkeypatch.setattr(extraction, "layout_tech", missing_technology)
    result = physical._extract(tmp_path, "unit", "", "", "", {})
    assert result["status"] == "NOT_MEASURED"
    assert result["detail"] == "native extraction technology is absent"


def test_public_analog_layout_forwards_block_configuration(tmp_path, monkeypatch):
    import analog_native_physical as physical

    project = project_at(tmp_path)
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text(json.dumps({
        'blocks': {'unit': {'steps': {'A11': {'max_row_width_um': 350}}}}
    }))
    output = tmp_path / 'output'
    output.mkdir()
    commands = CapturedCommands(output, report={})
    monkeypatch.setattr(analog_native_flow, '_dispatch',
                        lambda step, project, block, options, run:
                        physical.run_step(step, project, block, options, run))
    analog.execute(project, output, {'step': 'analog_layout'}, commands)
    argv = commands.calls[0][0]
    assert argv[argv.index('--max-row-width-um') + 1] == '350'


@pytest.mark.parametrize('bad_layout', [[], [{'status': 'FAIL'}],
                                      [{'status': 'PASS', 'ran': True, 'reused': True, 'exit_code': 0}],
                                      [{'status': 'PASS', 'ran': True, 'reused': False, 'exit_code': 0},
                                       {'status': 'FAIL'}]])
def test_block_pv_refuses_layout_from_failed_block_and_keeps_other_native_failure(tmp_path, monkeypatch, bad_layout):
    from flow_engine import ToolResult, evaluate

    project = project_at(tmp_path)
    docs = project / 'phase1/generated_docs/L5_ADI_SPEC.json'
    docs.write_text(json.dumps({'analog_blocks': [
        {'name': 'unit', 'type': 'ldo'}, {'name': 'other', 'type': 'ldo'}]}))
    old_gds = project / 'phase3/analog/unit/unit.gds'
    old_gds.parent.mkdir(parents=True)
    old_gds.write_bytes(b'older layout')
    layout = project / 'steps/analog_layout/result.json'
    layout.parent.mkdir(parents=True)
    layout.write_text(json.dumps({'status': 'FAIL', 'native_steps': [
        *({'name': 'A11.unit', **row} for row in bad_layout),
        {'name': 'A11.other', 'status': 'PASS', 'ran': True, 'reused': False, 'exit_code': 0},
    ]}))
    seen = []

    def dispatch(step, project, block, options, run):
        seen.append(block['name'])
        return {'status': 'FAIL', 'native_ran': True, 'exit_code': 1, 'detail': 'native DRC violation'}

    monkeypatch.setattr(analog_native_flow, '_dispatch', dispatch)
    output = tmp_path / 'output'
    output.mkdir()
    result = analog.execute(project, output, {'step': 'analog_block_physical_verification'}, CapturedCommands(output))
    assert seen == ['other']
    assert [row['status'] for row in result['native_steps']] == ['NOT_MEASURED', 'FAIL']
    assert evaluate(ToolResult(**result), []) == 'FAIL'


@pytest.mark.parametrize("layout_status, expected", [
    ("FAIL", "NOT_MEASURED"),
    ("NOT_MEASURED", "NOT_MEASURED"),
    ("PASS", "PASS"),
])
def test_public_pex_uses_completed_block_layout(tmp_path, monkeypatch, layout_status, expected):
    from flow_engine import ToolResult, evaluate

    project = project_at(tmp_path)
    source = project / "phase3/analog/unit/unit.gds"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"layout left on disk")
    publication = project / "steps/analog_layout/result.json"
    publication.parent.mkdir(parents=True)
    publication.write_text(json.dumps({"status": layout_status, "native_steps": [{
        "name": "A11.unit", "status": layout_status, "ran": True,
        "reused": False, "exit_code": 0 if layout_status == "PASS" else 1,
    }]}))
    seen = []

    def extract(step, project, block, options, run):
        seen.append(block["name"])
        return {"status": "PASS", "native_ran": True, "exit_code": 0}

    monkeypatch.setattr(analog_native_flow, "_dispatch", extract)
    output = tmp_path / "output"
    output.mkdir()
    result = analog.execute(project, output, {"step": "analog_parasitic_extraction"}, CapturedCommands(output))
    assert evaluate(ToolResult(**result), []) == expected
    assert seen == (["unit"] if expected == "PASS" else [])


def test_public_analog_rejects_non_object_config_without_dispatch(tmp_path, monkeypatch):
    project = project_at(tmp_path)
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text('[]')
    output = tmp_path / 'output'
    output.mkdir()
    calls = []
    monkeypatch.setattr(analog_native_flow, '_dispatch', lambda *args: calls.append(args))
    result = analog.execute(project, output, {'step': 'analog_layout'}, CapturedCommands(output))
    assert not calls
    assert result['ran'] is False
    assert any('analog_flow.json must contain an object' in row.get('reason', '')
               for row in result['native_steps'])


def test_public_analog_keeps_declared_active_block_guard(tmp_path, monkeypatch):
    project = project_at(tmp_path)
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text(json.dumps({'active_blocks': ['unit']}))
    output = tmp_path / 'output'
    output.mkdir()
    calls = []
    def dispatch(step, project, block, options, run):
        calls.append(options)
        return {'status': 'NOT_MEASURED', 'detail': 'active run', 'metrics': {}}
    monkeypatch.setattr(analog_native_flow, '_dispatch', dispatch)
    analog.execute(project, output, {'step': 'analog_netlist_and_sizing'}, CapturedCommands(output))
    assert calls[0]['active_blocks'] == ['unit']


@pytest.mark.parametrize('native_pdk,config_pdk,expected', [
    (None, 'gf180mcuD', None),
    (None, 'ihp-sg13g2', 'ihp-sg13g2'),
    (None, None, 'ihp-sg13g2'),
    ('ihp-sg13g2', 'gf180mcuD', 'ihp-sg13g2'),
    ('gf180mcuD', 'ihp-sg13g2', None),
])
def test_public_analog_resolves_configured_pdk_before_dispatch(tmp_path, monkeypatch, native_pdk, config_pdk, expected):
    project = project_at(tmp_path)
    docs = project / 'phase1/generated_docs'
    (docs / 'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields': {'pdk_target': 'ihp-sg13g2'}}))
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text(json.dumps({'pdk': config_pdk}))
    output = tmp_path / 'output'
    output.mkdir()
    calls = []
    def dispatch(step, project, block, options, run):
        calls.append(options['pdk'])
        return {'status': 'NOT_MEASURED', 'detail': 'selected', 'metrics': {}}
    monkeypatch.setattr(analog_native_flow, '_dispatch', dispatch)
    result = analog.execute(project, output, {'step': 'analog_layout'}, CapturedCommands(output),
                            config={'PDK': native_pdk} if native_pdk else None)
    if expected is None:
        assert not calls
        assert any('PDK mismatch' in row.get('reason', '') for row in result['native_steps'])
    else:
        assert calls == [expected]


@pytest.mark.parametrize('invalid', [0, False, [], {}])
def test_public_analog_rejects_selected_falsy_nonstring_pdk(tmp_path, monkeypatch, invalid):
    project = project_at(tmp_path)
    (project / 'phase1/generated_docs/L19_CONSTRAINTS_PDK.json').write_text(
        json.dumps({'fields': {'pdk_target': 'ihp-sg13g2'}}))
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text(json.dumps({'pdk': invalid}))
    output = tmp_path / 'output'
    output.mkdir()
    calls = []
    monkeypatch.setattr(analog_native_flow, '_dispatch', lambda *args: calls.append(args))
    result = analog.execute(project, output, {'step': 'analog_layout'}, CapturedCommands(output))
    assert not calls
    assert any('analog PDK selection must be a string' in row.get('reason', '')
               for row in result['native_steps'])


def test_explicit_native_pdk_overrides_unselected_invalid_config_pdk(tmp_path, monkeypatch):
    project = project_at(tmp_path)
    (project / 'phase1/generated_docs/L19_CONSTRAINTS_PDK.json').write_text(
        json.dumps({'fields': {'pdk_target': 'ihp-sg13g2'}}))
    (project / 'input').mkdir()
    (project / 'input/analog_flow.json').write_text(json.dumps({'pdk': 0}))
    output = tmp_path / 'output'
    output.mkdir()
    calls = []
    def dispatch(step, project, block, options, run):
        calls.append(options['pdk'])
        return {'status': 'NOT_MEASURED', 'detail': 'selected', 'metrics': {}}
    monkeypatch.setattr(analog_native_flow, '_dispatch', dispatch)
    analog.execute(project, output, {'step': 'analog_layout'}, CapturedCommands(output),
                   config={'PDK': 'ihp-sg13g2'})
    assert calls == ['ihp-sg13g2']


@pytest.mark.parametrize("counts,ran,expected", [
    ([0, 0], [True, True], 0),
    ([0, 3], [True, True], 3),
    ([0, None], [True, True], None),
    ([3, None], [True, True], None),
    ([0, 0], [True, False], None),
    ([0, True], [True, True], None),
])
def test_public_block_drc_reports_real_klayout_counts_for_all_blocks(tmp_path, monkeypatch, counts, ran, expected):
    project = project_at(tmp_path)
    doc = project / "phase1/generated_docs/L5_ADI_SPEC.json"
    body = json.loads(doc.read_text())
    body["analog_blocks"].append({"name": "second", "type": "ldo"})
    doc.write_text(json.dumps(body))
    output = tmp_path / "output"
    output.mkdir()
    def dispatch(_step, _project, block, _options, _run):
        index = 0 if block["name"] == "unit" else 1
        metric = {"status": "MEASURED", "value": counts[index]}
        return {"native_ran": ran[index], "status": "PASS", "metrics": {
            "drc": {"executed": True, "native": {"engines": {
                "KLayout.DRC": {"metric": metric}}}}}}
    monkeypatch.setattr(analog_native_flow, "_dispatch", dispatch)
    result = analog.execute(project, output, {"step": "analog_block_physical_verification"}, CapturedCommands(output))
    assert result["metrics"].get("klayout__drc_error__count") == expected
    assert "magic__illegal_overlap__count" not in result["metrics"]
    assert "design__lvs_error__count" not in result["metrics"]


@pytest.mark.parametrize('values,expected', [
    ([{'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 0},
      {'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 0}], (0, 0)),
    ([{'magic__illegal_overlap__count': 2, 'design__lvs_error__count': 1},
      {'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 3}], (2, 4)),
    ([{'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 0},
      {'magic__illegal_overlap__count': 0}], (0, None)),
    ([{'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 0},
      {'magic__illegal_overlap__count': True, 'design__lvs_error__count': 0}], (None, 0)),
])
def test_public_block_lvs_counts_require_each_native_block(tmp_path, monkeypatch, values, expected):
    project = project_at(tmp_path)
    doc = project / 'phase1/generated_docs/L5_ADI_SPEC.json'
    body = json.loads(doc.read_text())
    body['analog_blocks'].append({'name': 'second', 'type': 'ldo'})
    doc.write_text(json.dumps(body))
    output = tmp_path / 'output'
    output.mkdir()
    def dispatch(_step, _project, block, _options, _run):
        index = 0 if block['name'] == 'unit' else 1
        return {'native_ran': True, 'status': 'PASS', 'metrics': {
            'librelane_lvs': {'metrics': values[index]}}}
    monkeypatch.setattr(analog_native_flow, '_dispatch', dispatch)
    result = analog.execute(project, output, {'step': 'analog_block_physical_verification'}, CapturedCommands(output))
    assert (result['metrics'].get('magic__illegal_overlap__count'),
            result['metrics'].get('design__lvs_error__count')) == expected


def test_analog_signoff_cannot_reuse_an_unpublished_corner_report(tmp_path):
    from flow_engine import TABLE, ToolResult, evaluate, measure, read_json

    project = project_at(tmp_path, [{"name": "ENOB", "min": 14, "unit": "bit"}])
    report = project / "phase3/analog/unit/corner_results.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({
        "corners": [{"name": "nominal", "simulator_run": True, "enob": 14.1}],
    }))
    producer = project / "steps/analog_pre_layout_pvt_and_operating_range/result.json"
    producer.parent.mkdir(parents=True)
    row = read_json(TABLE)["steps"][99]

    def verdict():
        work = tmp_path / "output"
        result = ToolResult(**analog.execute(project, work, row["tool"], Commands(work)))
        checks = measure(row["checks"], result.metrics, {}, {"has_analog": True}, project)
        return evaluate(result, checks)

    producer.write_text(json.dumps({"status": "NOT_MEASURED", "reports": []}))
    assert verdict() == "NOT_MEASURED"
    producer.write_text(json.dumps({"status": "PASS", "reports": [str(report.relative_to(project))]}))
    assert verdict() == "PASS"
    report.write_text(json.dumps({
        "corners": [{"name": "nominal", "simulator_run": True, "enob": 13.9}],
    }))
    assert verdict() == "FAIL"


@pytest.mark.parametrize("layout_status, expected", [
    ("FAIL", "NOT_MEASURED"),
    ("NOT_MEASURED", "NOT_MEASURED"),
    ("PASS", "PASS"),
])
def test_characterized_views_use_current_block_layout(tmp_path, monkeypatch, layout_status, expected):
    from types import SimpleNamespace
    import analog_liberty_nonzero_delay_check as liberty
    from flow_engine import ToolResult, evaluate

    project = project_at(tmp_path)
    root = project / "phase3/analog"
    layout = root / "unit/layout.mag"
    layout.parent.mkdir(parents=True)
    layout.write_text("magic\n")
    package = root / "hardmacro/unit/unit.gds"
    package.parent.mkdir(parents=True)
    package.write_text("retained delivery")
    publication = project / "steps/analog_layout/result.json"
    publication.parent.mkdir(parents=True)
    publication.write_text(json.dumps({"status": layout_status, "native_steps": [{
        "name": "A11.unit", "status": layout_status, "ran": True, "reused": False,
        "exit_code": 0 if layout_status == "PASS" else 1,
    }]}))

    def bridge(commands, project):
        def run(program, argv):
            commands.run([program, *argv])
            if program == "analog_hardmacro_gds_emit.py":
                package.write_text("current delivery")
            return {"returncode": 0}
        return run

    monkeypatch.setattr(analog, "command_bridge", bridge)
    monkeypatch.setattr(liberty, "run_audit", lambda project: SimpleNamespace(
        findings=[], summary={"design_bound_blocks": ["unit"]}))
    output = tmp_path / "output"
    commands = CapturedCommands(output)
    result = analog.execute(project, output, {"step": "analog_characterized_views"}, commands)
    assert evaluate(ToolResult(**result), []) == expected
    if expected == "PASS":
        assert package.read_text() == "current delivery"
    else:
        assert not commands.calls
        assert not package.exists()


@pytest.mark.parametrize("postlayout, expected", [
    (None, "NOT_MEASURED"),
    (1.2, "PASS"),
    (0.8, "FAIL"),
])
def test_public_postlayout_does_not_grade_prelayout_corners(tmp_path, monkeypatch, postlayout, expected):
    from flow_engine import TABLE, ToolResult, evaluate, measure, read_json

    project = project_at(tmp_path)
    old_report = project / "phase3/analog/unit/corner_results.json"
    old_report.parent.mkdir(parents=True)
    old_report.write_text(json.dumps({
        "pvt_grid": [{"name": "nominal", "vout_v": 0.8, "simulator_run": True}],
    }))

    def dispatch(*args):
        if postlayout is None:
            return {"status": "NOT_MEASURED", "native_ran": True, "exit_code": 2}
        return {"status": "PASS", "native_ran": True, "exit_code": 0, "metrics": {
            "corners": [{"style": "nominal", "measurements": {"vout": postlayout}}],
        }}

    monkeypatch.setattr(analog_native_flow, "_dispatch", dispatch)
    row = read_json(TABLE)["steps"][45]
    work = tmp_path / "output"
    result = ToolResult(**analog.execute(project, work, row["tool"], Commands(work)))
    checks = measure(row["checks"], result.metrics, {}, {"analog_physical": True}, project)
    assert [check["status"] for check in checks] == [expected]
    assert evaluate(result, checks) == expected
