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


def test_macro_ground_is_a_return_not_a_second_domain(tmp_path):
    from power_domain_signal_crossing_check import _load_power_model

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    fields = {"power_domains": [
        {"name": "VSS", "power_net": "VDD", "ground_net": "VSS", "is_power_domain": False},
        {"name": "CORE", "power_net": "VDD", "ground_net": "VSS", "retention": True},
        {"name": "IO", "power_net": "VDD_IO", "elements": ["u_io"]}],
        "isolation_cells": [{"name": "guard", "supply": "VDD"}]}
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"fields": fields}))
    report = tmp_path / "emit.json"
    assert emitter.main([str(tmp_path), "--json", str(report)]) == 0
    result = json.loads(report.read_text())
    text = (tmp_path / result["upf"]).read_text()
    assert result["domains"] == text.count("create_power_domain ") == 2
    assert "PD_VSS" not in text and text.count("create_supply_port VDD_port ") == 1
    assert "set_retention RET_CORE -domain PD_CORE" in text
    assert "set_isolation ISO_guard -domain PD_CORE" in text
    assert "create_power_domain PD_IO -elements {u_io}" in text
    assert set(_load_power_model(tmp_path)[0]) == {"core", "io"}


def test_ground_entry_alone_cannot_supply_a_domain(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"power_domains": [
        {"name": "VSS", "power_net": "VDD", "ground_net": "VSS", "is_power_domain": False}]}))
    report = tmp_path / "emit.json"
    assert emitter.main([str(tmp_path), "--json", str(report)]) == 2
    assert json.loads(report.read_text())["verdict"] == "NOT_MEASURED"
    assert not (tmp_path / "phase2/stage2/constraints/chip_top.upf").exists()


@pytest.mark.parametrize("binding,strategy", [
    ({"retention": True}, {}),
    ({"elements": ["u_io"]}, {}),
    ({}, {"isolation_cells": [{"domain": "VSS"}]}),
    ({}, {"level_shifters": [{"from": "VSS"}]}),
])
def test_ground_binding_cannot_own_a_strategy(binding, strategy):
    fields = {"power_domains": [{"name": "CORE", "power_net": "VDD"},
                                {"name": "VSS", "is_power_domain": False, **binding}], **strategy}
    with pytest.raises(ValueError, match="ground binding"):
        emitter.render_upf(fields, "core", "L21")


@pytest.mark.parametrize("binding", [
    {"name": "VIO", "power_net": "VIO"},
    {"name": "VIO", "power_net": None},
    {"name": "VIO"},
    {"name": "VSS", "power_net": "VIO"},
    {"name": "VSS", "power_net": "VDD", "supply": "VIO"},
    {"name": "VSS", "rail": "VIO"},
    {"name": "VSS", "power_net": "VDD", "ground_net": "VSSA"},
])
def test_inconsistent_ground_binding_cannot_hide_supply(tmp_path, binding):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    fields = {"power_domains": [
        {"name": "CORE", "power_net": "VDD", "ground_net": "VSS"},
        {"is_power_domain": False, "ground_net": "VSS", **binding}]}
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps(fields))
    report = tmp_path / "emit.json"
    assert emitter.main([str(tmp_path), "--json", str(report)]) == 2
    assert json.loads(report.read_text())["verdict"] == "NOT_MEASURED"
    assert not (tmp_path / "phase2/stage2/constraints/chip_top.upf").exists()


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
