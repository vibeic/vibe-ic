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
        assert calls[-1].count("-DVIBEIC_POWER_AWARE") == 1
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


def test_upf_preserves_each_declared_ground():
    fields = {"power_domains": [
        {"name": "core", "power_net": "supply", "ground_net": "vss", "retention": True},
        {"name": "io", "power_net": "io_supply", "ground_net": "io_return"},
    ]}
    lines = emitter.render_upf(fields, "top", "intent.json").splitlines()
    for domain, ground in (("core", "vss"), ("io", "io_return")):
        assert f"create_supply_net {ground} -domain PD_{domain}" in lines
        assert any(line.startswith(f"set_domain_supply_net PD_{domain} ") and
                   line.endswith(f"-primary_ground_net {ground}") for line in lines)
    assert any(line.endswith("-retention_ground_net vss") for line in lines)


def test_upf_reuses_only_previously_created_ground_and_legacy_absence():
    fields = {"power_domains": [
        {"name": "core", "power_net": "VCC"},
        {"name": "io", "power_net": "VIO", "ground_net": "RET_IO", "retention": True},
        {"name": "aux", "power_net": "VAUX", "ground_net": "VSS"},
        {"name": "analog", "power_net": "VANA", "ground_net": "RET_IO"},
    ]}
    lines = emitter.render_upf(fields, "top", "intent.json").splitlines()
    assert "create_supply_net VSS -domain PD_core" in lines
    assert "create_supply_net RET_IO -domain PD_io" in lines
    assert "create_supply_net VSS -domain PD_aux -reuse" in lines
    assert "create_supply_net RET_IO -domain PD_analog -reuse" in lines
    assert "set_domain_supply_net PD_analog -primary_power_net VANA -primary_ground_net RET_IO" in lines
    assert "set_retention RET_io -domain PD_io -retention_power_net VIO -retention_ground_net RET_IO" in lines


@pytest.mark.parametrize("unknown", [None, "", False, 0, 3, [], {}, " ", "RET SW", "[RET]", "-reuse", "RET\x00", "\x01RET", "RET\u200b"])
def test_upf_rejects_explicit_unknown_or_malformed_ground(tmp_path, unknown):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"power_domains": [
        {"name": "CORE", "power_net": "VDD", "ground_net": unknown}]}))
    report = tmp_path / "emit.json"
    assert emitter.main([str(tmp_path), "--json", str(report)]) == 2
    assert json.loads(report.read_text())["verdict"] == "NOT_MEASURED"
    assert not (tmp_path / "phase2/stage2/constraints/chip_top.upf").exists()


def test_upf_reuses_shared_power_and_cross_role_named_net_without_duplicate_port():
    # Document rail synthesis can produce multiple ground rows backed by the
    # same primary_power. A named rail can also be another domain's return.
    fields = {"power_domains": [
        {"name": "core", "power_net": "VCC", "ground_net": "VSS"},
        {"name": "io", "power_net": "VCC", "ground_net": "GND_IO"},
        {"name": "stacked", "power_net": "V_HI", "ground_net": "VCC"},
        {"name": "low", "power_net": "GND_IO", "ground_net": "V_LO"},
    ]}
    lines = emitter.render_upf(fields, "top", "intent.json").splitlines()
    assert "create_supply_net VCC -domain PD_core" in lines
    assert "create_supply_net VCC -domain PD_io -reuse" in lines
    assert "create_supply_net VCC -domain PD_stacked -reuse" in lines
    assert "create_supply_net GND_IO -domain PD_low -reuse" in lines
    assert sum(line.startswith("create_supply_port VCC_port ") for line in lines) == 1
    assert lines.count("connect_supply_net VCC -ports VCC_port") == 1
    assert "create_supply_port GND_IO_port -domain PD_low" in lines
    assert "set_domain_supply_net PD_stacked -primary_power_net V_HI -primary_ground_net VCC" in lines


@pytest.mark.parametrize("fields", [
    {"power_domains": [{"name": "core", "power_net": "SAME", "ground_net": "SAME"}]},
    {"power_domains": [{"name": "core", "power_net": "VCC", "ground_net": "VSS"},
                       {"name": "core", "power_net": "VIO", "ground_net": "VSS"}]},
])
def test_upf_refuses_repeated_domain_or_same_net_power_ground(fields):
    with pytest.raises(ValueError):
        emitter.render_upf(fields, "top", "intent.json")


def test_upf_preserves_printable_literal_ground_names():
    fields = {"power_domains": [
        {"name": "core", "power_net": "VCC", "ground_net": "vss!"},
        {"name": "io", "power_net": "VIO", "ground_net": "RET_A.2"},
    ]}
    lines = emitter.render_upf(fields, "top", "intent.json").splitlines()
    assert "create_supply_net vss! -domain PD_core" in lines
    assert "set_domain_supply_net PD_core -primary_power_net VCC -primary_ground_net vss!" in lines
    assert "create_supply_net RET_A.2 -domain PD_io" in lines
    assert "set_domain_supply_net PD_io -primary_power_net VIO -primary_ground_net RET_A.2" in lines
