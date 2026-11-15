import json
import os
import shutil
import sys

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import tapeout_declaration_gen as declaration
import tapeout_precheck as precheck


@pytest.fixture
def native_provider(tmp_path, monkeypatch):
    project = tmp_path / "project"
    profile = project / "input/submission_template/provider_target.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({"provider": "wafer.space", "technical_target": {
        "slot": "1x1", "dimensions_um": [3932, 5122], "packaging": "bare_die"}}))
    gds = tmp_path / "current.gds"
    gds.write_bytes(b"native-command unit input")
    monkeypatch.setattr(declaration, "measure_final", lambda *args, **kwargs: {
        "verdict": "PASS", "exit_code": 0, "measurement": None,
        "declared_contract": {"answers": {}}, "gds": str(gds)})
    prefix = tmp_path / "tool"
    (prefix / "bin").mkdir(parents=True)
    command = prefix / "bin/gf180mcu-precheck"
    record = tmp_path / "invocation.json"
    command.write_text(f"#!{sys.executable}\n" + """import json, os, sys
from pathlib import Path
Path(os.environ['PROVIDER_RECORD']).write_text(json.dumps({
    'argv': sys.argv[1:], 'pdk': os.environ.get('PDK'),
    'pdk_root': os.environ.get('PDK_ROOT')}))
raise SystemExit(int(os.environ['PROVIDER_RC']))
""")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(command.parent) + ":" + os.environ["PATH"])
    monkeypatch.setenv("PROVIDER_RECORD", str(record))
    monkeypatch.setenv("PROVIDER_RC", "0")
    config = {"DESIGN_NAME": "arbitrary_top", "PDK": "gf180mcuD",
              "PDK_ROOT": str(tmp_path / "native-pdk")}
    return project, profile, gds, record, config


@pytest.mark.parametrize("code, expected", [(0, "PASS"), (1, "FAIL")])
def test_declared_provider_owns_its_native_verdict(native_provider, tmp_path, monkeypatch,
                                                  code, expected):
    project, _, gds, record, config = native_provider
    monkeypatch.setenv("PROVIDER_RC", str(code))
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "tapeout_precheck")
    raw = adapters.execute(project, tmp_path / "row", row["tool"],
        {"delivery_target": "shippable_gds"}, state={"gds": str(gds)}, config=config)
    features = engine.design_features(project, {"delivery_target": "shippable_gds"}, table)
    result = engine.ToolResult(**raw)
    checks = engine.measure(row["checks"], result.metrics, config, features, project)
    assert engine.evaluate(result, checks) == expected
    invocation = json.loads(record.read_text())
    argv = invocation["argv"]
    assert argv[argv.index("--input") + 1] == str(gds)
    assert argv[argv.index("--top") + 1] == "arbitrary_top"
    assert argv[argv.index("--slot") + 1] == "1x1"
    assert invocation["pdk"] == config["PDK"]
    assert invocation["pdk_root"] == config["PDK_ROOT"]
    assert not {"--from", "--to", "--skip", "--last-run", "--with-initial-state", "--output", "--cob"}.intersection(argv)
    assert "provider_design_rule_errors" not in result.metrics
    native = next(step for step in result.native_steps if step["name"] == "gf180mcu-precheck")
    assert native["exit_code"] == code


def test_provider_cob_is_an_explicit_native_option(native_provider, tmp_path):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value["technical_target"]["packaging"] = "CoB"
    profile.write_text(json.dumps(value))
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")
    assert result["verdict"] == "PASS"
    assert "--cob" in json.loads(record.read_text())["argv"]


def test_provider_assigned_id_reaches_the_native_tool(native_provider, tmp_path):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value["technical_target"]["assigned_id"] = "A0B1C2D3"
    profile.write_text(json.dumps(value))
    assert precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")["verdict"] == "PASS"
    argv = json.loads(record.read_text())["argv"]
    assert "--id" in argv
    assert argv[argv.index("--id") + 1] == "A0B1C2D3"


def test_malformed_packaging_is_not_silently_non_cob(native_provider, tmp_path):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value["technical_target"]["packaging"] = {"kind": "CoB"}
    profile.write_text(json.dumps(value))
    assert precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")["verdict"] == "NOT_MEASURED"
    assert not record.exists()


def test_missing_provider_command_stays_unmeasured(native_provider, tmp_path, monkeypatch):
    project, _, gds, record, config = native_provider
    original = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs:
        None if name == "gf180mcu-precheck" else original(name, *args, **kwargs))
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")
    assert result["verdict"] == "NOT_MEASURED"
    assert not record.exists()


def test_unknown_provider_is_not_silently_omitted(native_provider, tmp_path):
    project, profile, gds, record, config = native_provider
    value = json.loads(profile.read_text())
    value["provider"] = "another-provider"
    profile.write_text(json.dumps(value))
    result = precheck.execute(project, gds=gds, config=config, directory=tmp_path / "row")
    assert result["verdict"] == "NOT_MEASURED"
    assert not record.exists()


def test_provider_feature_follows_the_actual_input(native_provider):
    project, _, _, _, _ = native_provider
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_PHYSICAL.json").write_text(json.dumps({"fields": {"provider_deck_declared": False}}))
    sources = {}
    features = engine.design_features(project, {"delivery_target": "shippable_gds"},
                                     engine.read_json(engine.TABLE), sources=sources)
    assert features["provider_deck_declared"] is True
    assert "provider_target.json" in sources["provider_deck_declared"]
