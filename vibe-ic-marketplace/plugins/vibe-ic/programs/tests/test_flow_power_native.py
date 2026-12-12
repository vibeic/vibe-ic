"""Power intent is emitted before RTL without inventing state-analysis results."""
import json
from pathlib import Path
import subprocess

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import l21_to_upf_emit as emitter


@pytest.mark.parametrize("code,expected", [(0, "NOT_MEASURED"), (1, "FAIL"), (2, "NOT_MEASURED")])
def test_power_intent_runs_before_rtl(tmp_path, monkeypatch, code, expected):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_IMPLEMENTATION.json").write_text(json.dumps({"top_module": "core"}))
    calls = []

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        calls.append(argv)
        assert argv[argv.index("--top") + 1] == "core"
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps({"verdict": "PASS"}))
        self.records.append({"exit_code": code, "log": str(self.directory / "emit.log")})
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_intent_and_domain_rules")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {}))
    assert len(calls) == 1
    assert not (tmp_path / "phase2/stage1/rtl").exists()
    assert "illegal_power_states" not in native.metrics
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True})
    assert engine.evaluate(native, measured) == expected


def test_emitter_preserves_domain_elements(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_DOMAIN_PLAN.json").write_text(json.dumps({"fields": {"power_domains": [
        {"name": "AON", "power_net": "VDD_AON", "elements": ["u_aon"]},
        {"name": "SW", "power_net": "VDD_SW", "elements": ["u_counter"]}]}}))
    assert emitter.main([str(tmp_path), "--top", "core"]) == 0
    text = (tmp_path / "phase2/stage2/constraints/core.upf").read_text()
    assert "create_power_domain PD_AON -elements {u_aon}" in text
    assert "create_power_domain PD_SW -elements {u_counter}" in text
    assert "-include_scope" not in text


def test_undeclared_top_uses_existing_emitter_default(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": None, "top_module_status": "top_undeclared"}))
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"fields": {
        "power_domains": [{"name": "CORE", "power_net": "VDD", "elements": ["u_core"]}]}}))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_intent_and_domain_rules")
    directory = tmp_path / "step"
    directory.mkdir()
    native = engine.ToolResult(**adapters.execute(tmp_path, directory, row["tool"], {}))
    report_path = next(Path(path) for path in native.reports if Path(path).name == "upf_emit.json")
    report = json.loads(report_path.read_text())
    assert report["upf"] == "phase2/stage2/constraints/chip_top.upf"
    text = (tmp_path / report["upf"]).read_text()
    assert "set_design_top chip_top" in text
    assert "create_power_domain PD_CORE -elements {u_core}" in text
    assert native.native_steps[0]["ran"] is True
    assert "illegal_power_states" not in native.metrics
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True})
    assert engine.evaluate(native, measured) == "NOT_MEASURED"
    assert not (tmp_path / "phase2/stage1/rtl").exists()


def test_missing_supply_is_not_a_design_failure(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"power_domains": [{"name": "SW"}]}))
    report = tmp_path / "emit.json"
    assert emitter.main([str(tmp_path), "--json", str(report)]) == 2
    assert json.loads(report.read_text())["verdict"] == "NOT_MEASURED"


@pytest.mark.parametrize("code,output,expected", [
    (0, "ORACLE_TB_DONE pass=4/4", "PASS"),
    (0, "ORACLE_TB_DONE pass=3/4", "FAIL"),
    (0, "Simulation finished", "NOT_MEASURED"),
    (1, "** Fatal: incorrect isolation", "FAIL"),
    (None, "", "NOT_MEASURED"),
])
def test_power_simulation_reads_native_assertions(tmp_path, monkeypatch, code, output, expected):
    rtl, bench, upf = [tmp_path / name for name in ("core.sv", "tb_power.sv", "power.upf")]
    rtl.write_text("module core; endmodule\n")
    bench.write_text("module tb_power; core dut(); endmodule\n")
    upf.write_text("create_power_domain MAIN -elements {.}\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"upf_path": "power.upf"}))
    monkeypatch.setattr(adapters, "inputs", lambda *args: ([rtl], "core", {}))
    monkeypatch.setattr(adapters, "simulation_sources", lambda *args: ([rtl], []))
    calls = []

    def run(self, argv, **kwargs):
        calls.append(list(map(str, argv)))
        assert "--upf" in calls[-1] and "--error-exit" in calls[-1]
        if code is None:
            return None
        self.records.append({"exit_code": code, "log": str(self.directory / "xezim.log")})
        return subprocess.CompletedProcess(argv, code, output, "")

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_aware_state_transitions")
    tool = {**row["tool"], "testbenches": [str(bench)]}
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", tool, {}))
    assert len(calls) == 1
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True, "has_digital": True})
    assert engine.evaluate(native, measured) == expected
    if "ORACLE_TB_DONE" in output:
        assert native.metrics["isolation_retention_behavior_errors"] == (0 if "4/4" in output else 1)
    else:
        assert "isolation_retention_behavior_errors" not in native.metrics


@pytest.mark.parametrize("location,explicit", [
    ("local", False), ("peer", False), ("peer", True), ("outside", True),
])
def test_power_bench_compiles_and_reports_only_its_own_stimulus(tmp_path, monkeypatch, location, explicit):
    from flow_power import simulation

    project = tmp_path / "project"
    rtl = project / "core.sv"
    upf = project / "phase2/stage2/constraints/core.upf"
    upf.parent.mkdir(parents=True)
    rtl.write_text("module core; endmodule\n")
    upf.write_text("create_power_domain MAIN -elements {.}\n")
    folder = tmp_path / "run" if location == "outside" else project / "phase2/stage1/sim/tb"
    folder.mkdir(parents=True)
    plain, bench = folder / "tb_core.v", folder / "tb_core.sv"
    for path in (plain, bench):
        path.write_text("module tb_core; core dut(); endmodule\n")
    stimulus = folder / "tb_core.sv.upf.svh"
    if location == "peer":
        stimulus.symlink_to(tmp_path / stimulus.name)
    stimulus.write_text("bind tb_core supplies rails();\n")
    tool = {"top": "core", "rtl": [rtl]}
    if explicit:
        tool["testbenches"] = [plain, bench]
    calls = []
    monkeypatch.setattr(adapters.Commands, "run", lambda self, argv, **kw: calls.append(argv))
    result = simulation(project, project / "step", tool)
    expected = [bench] if location == "peer" else [bench, stimulus]
    assert len(calls) == 2
    assert calls[0][calls[0].index(rtl):] == [rtl, plain]
    assert calls[1][calls[1].index(rtl):] == [rtl, *expected]
    assert result["reports"] == list(map(str, [upf, plain, *expected]))


@pytest.mark.parametrize("use", ["procedural", "relative", "bind", "nested"])
def test_power_bench_included_stimulus_is_not_a_second_source(tmp_path, monkeypatch, use):
    from flow_power import simulation

    rtl = tmp_path / "core.sv"
    rtl.write_text("module core; endmodule\n")
    upf = tmp_path / "phase2/stage2/constraints/core.upf"
    upf.parent.mkdir(parents=True)
    upf.write_text("create_power_domain MAIN -elements {.}\n")
    bench = tmp_path / "phase2/stage1/sim/tb/tb_core.sv"
    bench.parent.mkdir(parents=True)
    stimulus = bench.with_name(bench.name + ".upf.svh")
    directive = f'`include "{stimulus.name}"\n'
    if use in ("procedural", "relative"):
        stimulus.write_text('#1 ok = supply_on("VDD", 1.1);\n')
        if use == "relative":
            directive = f'  `include "./{stimulus.name}"\n'
        bench.write_text("module tb_core; import UPF::*; bit ok; core dut();\n"
                         f"initial begin\n{directive}end\nendmodule\n")
    else:
        stimulus.write_text("module supplies; endmodule\nbind tb_core supplies rails();\n")
        if use == "nested":
            (bench.parent / "startup.svh").write_text(directive)
            directive = '`include "startup.svh"\n'
        bench.write_text("module tb_core; core dut(); endmodule\n" + directive)
    calls = []
    monkeypatch.setattr(adapters.Commands, "run", lambda self, argv, cwd: calls.append((argv, cwd)))
    result = simulation(tmp_path, tmp_path / "step", {"top": "core", "rtl": [rtl]})
    (argv, cwd), = calls
    assert cwd == bench.parent and argv[argv.index("-I") + 1] == bench.parent
    assert argv[argv.index(rtl):] == [rtl, bench]
    assert result["reports"] == list(map(str, [upf, bench, stimulus]))


@pytest.mark.parametrize("length", [247, 248, 255])
def test_plain_power_bench_at_filename_boundary(tmp_path, monkeypatch, length):
    from flow_power import simulation

    upf = tmp_path / "phase2/stage2/constraints/core.upf"
    upf.parent.mkdir(parents=True)
    upf.write_text("create_power_domain MAIN -elements {.}\n")
    rtl = tmp_path / "core.sv"
    rtl.write_text("module core; endmodule\n")
    bench = tmp_path / ("tb_" + "a" * (length - 6) + ".sv")
    bench.write_text("module tb_core; core dut(); endmodule\n")
    calls = []
    monkeypatch.setattr(adapters.Commands, "run", lambda self, argv, **kw: calls.append(argv))
    result = simulation(tmp_path, tmp_path / "step", {"top": "core", "rtl": [rtl], "testbenches": [bench]})
    assert len(calls) == 1 and calls[0][-2:] == [rtl, bench]
    assert result["reports"] == [str(upf), str(bench)]


@pytest.mark.parametrize("first,expected", [
    ("ORACLE_TB_DONE pass=4/4", "NOT_MEASURED"),
    ("ORACLE_TB_DONE pass=3/4", "FAIL"),
])
def test_power_simulation_preserves_failure_with_an_unmeasured_bench(tmp_path, monkeypatch, first, expected):
    from flow_power import simulation

    benches = [tmp_path / "tb_first.sv", tmp_path / "tb_second.sv"]
    for bench in benches:
        bench.write_text(f"module {bench.stem}; endmodule\n")
    upf = tmp_path / "phase2/stage2/constraints/core.upf"
    upf.parent.mkdir(parents=True)
    upf.write_text("create_power_domain MAIN -elements {.}\n")
    monkeypatch.setattr(adapters, "inputs", lambda *args: ([], "core", {}))
    monkeypatch.setattr(adapters, "simulation_sources", lambda *args: ([], []))
    outputs = iter((first, "Simulation finished"))

    def run(self, argv, **kwargs):
        self.records.append({"exit_code": 0, "log": str(self.directory / "xezim.log")})
        return subprocess.CompletedProcess(argv, 0, next(outputs), "")

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_aware_state_transitions")
    tool = {**row["tool"], "testbenches": benches}
    native = engine.ToolResult(**simulation(tmp_path, tmp_path / "step", tool))
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True, "has_digital": True})
    assert engine.evaluate(native, measured) == expected


@pytest.mark.parametrize("code,output,expected", [
    (0, "UPF read", "NOT_MEASURED"),
    (1, 'invalid command name "set_design_top"', "NOT_MEASURED"),
    (1, "UPF-0014 isolation control is invalid", "FAIL"),
    (None, "", "NOT_MEASURED"),
])
def test_implemented_upf_read_preserves_measurement_gaps(tmp_path, monkeypatch, code, output, expected):
    database, upf = tmp_path / "core.odb", tmp_path / "core.upf"
    database.write_text("")
    upf.write_text("set_design_top core\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"upf_path": "core.upf"}))
    calls = []

    def run(self, argv, **kwargs):
        calls.append(list(map(str, argv)))
        script = Path(calls[-1][-1]).read_text()
        assert "read_db " in script and "read_upf -file " in script
        assert "initialize_floorplan" not in script
        if code is None:
            return None
        self.records.append({"exit_code": code, "log": str(self.directory / "openroad.log")})
        return subprocess.CompletedProcess(argv, code, output, "")

    monkeypatch.setattr(adapters.Commands, "run", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "implemented_power_intent_consistency")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"odb": str(database)}, config={"DESIGN_NAME": "core"}))
    assert len(calls) == 1
    assert native.metrics == {}
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True, "physical": True})
    assert engine.evaluate(native, measured) == expected
