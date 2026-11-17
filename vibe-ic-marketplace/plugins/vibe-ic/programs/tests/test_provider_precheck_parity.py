import json
import os
import struct
import sys

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import handoff_lint
import provider_native_precheck as native
import tapeout_declaration_gen as declaration


def _record(kind, data=b""):
    if len(data) % 2:
        data += b"\0"
    return struct.pack(">HBB", len(data) + 4, kind, 6 if kind == 0x06 else 0) + data


def _stream(names):
    body = _record(0x00, b"\x00\x06")
    for name in names:
        body += _record(0x05, b"\0" * 24) + _record(0x06, name.encode()) + _record(0x07)
    return body + _record(0x04)


def test_structure_names_keep_duplicates_and_context(tmp_path):
    gds = tmp_path / "a.gds"
    gds.write_bytes(_stream(["TOP", "leaf", "leaf", handoff_lint.CONTEXT_CELL]))
    assert handoff_lint.structure_names(gds) == ["TOP", "leaf", "leaf", handoff_lint.CONTEXT_CELL]


def test_provider_keys_and_published_limits():
    assert handoff_lint.provider_key("IHP") == "ihp"
    assert handoff_lint.provider_key("ChipFoundry") == "chipfoundry"
    assert handoff_lint.provider_key("wafer.space") is None
    rules = json.loads(handoff_lint.RULES.read_text())["providers"]
    assert rules["ihp"]["limits"]["max_vertices"] == 8000
    assert rules["chipfoundry"]["limits"] == {}
    assert native.applies("IHP") and native.applies("chipfoundry") and not native.applies("wafer.space")


def test_layer_properties_are_read_from_the_pdk(tmp_path):
    tech = tmp_path / "pdk/libs.tech/klayout/tech"
    tech.mkdir(parents=True)
    (tech / "x.lyp").write_text("<layer-properties><properties><source>Metal1.drawing 8/0@1</source>"
                                "</properties><properties><source>*/*@*</source></properties></layer-properties>")
    layers, path = handoff_lint.pdk_layers(tmp_path, "pdk")
    assert layers == {(8, 0)} and path.endswith("x.lyp")


@pytest.fixture
def ihp_project(tmp_path, monkeypatch):
    project = tmp_path / "project"
    profile = project / "input/submission_template/provider_target.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({"provider": "IHP", "technical_target": {
        "slot": "seal_1200", "dimensions_um": [1200, 1200]}}))
    gds = tmp_path / "final.gds"
    gds.write_bytes(_stream(["TOP"]))
    monkeypatch.setattr(declaration, "measure_final", lambda *args, **kwargs: {
        "verdict": "PASS", "exit_code": 0, "measurement": None,
        "declared_contract": {"answers": {}}, "gds": str(gds)})
    script = tmp_path / "pdks/ihp-sg13g2/libs.tech/klayout/tech/drc/run_drc.py"
    script.parent.mkdir(parents=True)
    record = tmp_path / "invocation.json"
    script.write_text("import json, os, sys\nfrom pathlib import Path\n"
                      "Path(os.environ['PROVIDER_RECORD']).write_text(json.dumps(sys.argv[1:]))\n"
                      "raise SystemExit(int(os.environ['PROVIDER_RC']))\n")
    monkeypatch.setenv("PROVIDER_RECORD", str(record))
    lint = tmp_path / "lint_rc"
    monkeypatch.setattr(native.handoff_lint, "__file__", str(tmp_path / "fake_lint.py"))
    (tmp_path / "fake_lint.py").write_text("import os\nraise SystemExit(int(os.environ['LINT_RC']))\n")
    config = {"DESIGN_NAME": "TOP", "PDK": "ihp-sg13g2", "PDK_ROOT": str(tmp_path / "pdks")}
    return project, gds, record, config


@pytest.mark.parametrize("drc, lint, expected", [(0, 0, "PASS"), (1, 0, "FAIL"), (0, 1, "FAIL")])
def test_ihp_minimum_drc_and_lint_own_the_verdict(ihp_project, tmp_path, monkeypatch, drc, lint, expected):
    project, gds, record, config = ihp_project
    monkeypatch.setenv("PROVIDER_RC", str(drc))
    monkeypatch.setenv("LINT_RC", str(lint))
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "tapeout_precheck")
    raw = adapters.execute(project, tmp_path / "row", row["tool"],
        {"delivery_target": "shippable_gds"}, state={"gds": str(gds)}, config=config)
    result = engine.ToolResult(**raw)
    features = engine.design_features(project, {"delivery_target": "shippable_gds"}, table)
    assert engine.evaluate(result, engine.measure(row["checks"], result.metrics, config, features, project)) == expected
    argv = json.loads(record.read_text())
    assert f"--path={gds}" in argv and "--minimum_drc" in argv and "--topcell=TOP" in argv
    provider = next(step for step in result.native_steps if step.get("check") == "operator_precheck")
    assert provider["precheck"]["status"] == ("PASS" if drc == 0 else "FAIL")


def test_ihp_precheck_needs_an_ihp_pdk(ihp_project, tmp_path, monkeypatch):
    project, gds, record, config = ihp_project
    monkeypatch.setenv("LINT_RC", "0")
    out = native.run("IHP", gds, {**config, "PDK": "sky130A"}, tmp_path / "row")
    assert out["precheck"]["status"] == "NOT_MEASURED" and out["status"] == "NOT_MEASURED"
    assert not record.exists()


def test_chipfoundry_stages_the_stream_under_its_own_top(tmp_path, monkeypatch):
    bin_dir, caravel, pdk = tmp_path / "bin", tmp_path / "caravel", tmp_path / "pdks/sky130A"
    for path in (bin_dir, caravel, pdk):
        path.mkdir(parents=True)
    tool = bin_dir / "cf-precheck"
    record = tmp_path / "cf.json"
    tool.write_text(f"#!{sys.executable}\nimport json, sys, os\nfrom pathlib import Path\n"
                    "args = sys.argv[1:]\nproject = Path(args[args.index('-i') + 1])\n"
                    f"Path({str(record)!r}).write_text(json.dumps({{'argv': args, 'gds': sorted(p.name for p in (project / 'gds').iterdir())}}))\n"
                    "raise SystemExit(254)\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("GOLDEN_CARAVEL", str(caravel))
    monkeypatch.setattr(native.handoff_lint, "__file__", str(tmp_path / "fake_lint.py"))
    (tmp_path / "fake_lint.py").write_text("raise SystemExit(0)\n")
    gds = tmp_path / "final.gds"
    gds.write_bytes(_stream(["chip_top"]))
    out = native.run("ChipFoundry", gds, {"DESIGN_NAME": "chip_top", "PDK": "sky130A",
                                          "PDK_ROOT": str(tmp_path / "pdks")}, tmp_path / "row")
    seen = json.loads(record.read_text())
    assert seen["gds"] == ["chip_top.gds"]
    assert seen["argv"][seen["argv"].index("-p") + 1] == str(pdk)
    assert out["precheck"]["status"] == "FAIL" and out["status"] == "FAIL"
