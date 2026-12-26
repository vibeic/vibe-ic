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


@pytest.fixture
def cf_tool(tmp_path, monkeypatch):
    bin_dir, caravel, pdk = tmp_path / "bin", tmp_path / "caravel", tmp_path / "pdks/sky130A"
    for path in (bin_dir, caravel, pdk):
        path.mkdir(parents=True)
    tool = bin_dir / "cf-precheck"
    record, lint_record = tmp_path / "cf.json", tmp_path / "lint.json"
    tool.write_text(f"#!{sys.executable}\nimport json, sys, os\nfrom pathlib import Path\n"
                    "args = sys.argv[1:]\nproject = Path(args[args.index('-i') + 1])\n"
                    f"Path({str(record)!r}).write_text(json.dumps({{'argv': args, 'gds': sorted(p.name for p in (project / 'gds').iterdir()), "
                    f"'text': {{os.path.relpath(os.path.join(d, f), project): Path(d, f).read_text() "
                    f"for d, _, names in os.walk(project, followlinks=True) for f in names if not f.endswith('.gds')}}}}))\n"
                    "raise SystemExit(int(os.environ.get('CF_RC', '254')))\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("GOLDEN_CARAVEL", str(caravel))
    monkeypatch.setattr(native.handoff_lint, "__file__", str(tmp_path / "fake_lint.py"))
    (tmp_path / "fake_lint.py").write_text(
        f"import json, sys\nfrom pathlib import Path\n"
        f"Path({str(lint_record)!r}).write_text(json.dumps(sys.argv[1:]))\nraise SystemExit(0)\n")
    return record, lint_record, pdk


def _layout(path, top, child=None):
    import klayout.db as kdb
    layout = kdb.Layout()
    cell = layout.create_cell(top)
    cell.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 100, 100))
    if child:
        inner = layout.create_cell(child)
        inner.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 50, 50))
        cell.insert(kdb.CellInstArray(inner.cell_index(), kdb.Trans()))
    layout.write(str(path))


def test_chipfoundry_stages_the_stream_under_its_own_top(cf_tool, tmp_path):
    record, _, pdk = cf_tool
    gds = tmp_path / "final.gds"
    gds.write_bytes(_stream(["chip_top"]))
    out = native.run("ChipFoundry", gds, {"DESIGN_NAME": "chip_top", "PDK": "sky130A",
                                          "PDK_ROOT": str(tmp_path / "pdks")}, tmp_path / "row")
    seen = json.loads(record.read_text())
    assert seen["gds"] == ["chip_top.gds"]
    assert seen["argv"][seen["argv"].index("-p") + 1] == str(pdk)
    assert out["precheck"]["status"] == "FAIL" and out["status"] == "FAIL"


@pytest.mark.parametrize("wrapper", native.CHIPFOUNDRY_WRAPPERS)
def test_chipfoundry_runs_every_wrapper_type_under_its_wrapper_name(cf_tool, tmp_path, monkeypatch, wrapper):
    record, lint_record, _ = cf_tool
    monkeypatch.setenv("CF_RC", "2")
    gds = tmp_path / "final.gds"
    _layout(gds, wrapper)
    out = native.run("ChipFoundry", gds, {"DESIGN_NAME": "chip_top", "PDK": "sky130A",
                                          "PDK_ROOT": str(tmp_path / "pdks")}, tmp_path / "row")
    assert json.loads(record.read_text())["gds"] == [f"{wrapper}.gds"]
    lint = json.loads(lint_record.read_text())
    assert lint[lint.index("--top") + 1] == wrapper
    assert out["precheck"]["exit_code"] == 2 and out["status"] == "FAIL"


@pytest.mark.parametrize("shape", ["standalone", "nested", "truncated", "malformed"])
def test_declared_chipfoundry_never_passes_a_stream_it_refuses(cf_tool, tmp_path, monkeypatch, shape):
    record, lint_record, _ = cf_tool
    project = tmp_path / "project"
    profile = project / "input/submission_template/provider_target.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({"provider": "ChipFoundry", "technical_target": {}}))
    gds = tmp_path / "final.gds"
    if shape == "nested":
        _layout(gds, "caravel", "user_project_wrapper")
    else:
        _layout(gds, "chip_top")
    if shape == "truncated":
        data = gds.read_bytes()
        gds.write_bytes(data[:data.rindex(b"\x00\x04\x04\x00")])
    elif shape == "malformed":
        gds.write_text("not a layout")
    design = "user_project_wrapper" if shape == "nested" else "chip_top"
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "tapeout_precheck")
    monkeypatch.setattr(declaration, "measure_final", lambda *args, **kwargs: {
        "verdict": "PASS", "exit_code": 0, "measurement": None, "gds": str(gds)})
    raw = adapters.execute(project, tmp_path / "row", row["tool"], {},
                           state={"gds": str(gds)}, config={"DESIGN_NAME": design, "PDK": "sky130A",
                                                            "PDK_ROOT": str(tmp_path / "pdks")})
    provider = raw["native_steps"][-1]
    assert json.loads(record.read_text())["gds"] == [f"{design}.gds"]
    assert lint_record.exists() and provider["handoff_lint"]["status"] == "PASS"
    assert provider["ran"] and provider["status"] == "FAIL"
    assert engine.evaluate(engine.ToolResult(**raw), []) == "FAIL"


def _execute_wrapper(tmp_path, monkeypatch, measured, state=None, config=None):
    project = tmp_path / "project"
    profile = project / "input/submission_template/provider_target.json"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps({"provider": "ChipFoundry", "technical_target": {}}))
    gds = tmp_path / "final.gds"
    _layout(gds, "user_project_wrapper")
    box = measured
    monkeypatch.setattr(declaration, "measure_final", lambda *args, **kwargs: {
        "verdict": "PASS", "exit_code": 0, "gds": str(gds), "measurement": {
            "top_cell": "user_project_wrapper", "database_unit_um": 0.001, "bbox_um": box,
            "width_um": box[2] - box[0], "height_um": box[3] - box[1],
            "polygon_count": 1, "zero_area_polygon_count": 0}})
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "tapeout_precheck")
    return adapters.execute(project, tmp_path / "row", row["tool"], {}, state={"gds": str(gds), **(state or {})},
                            config={"DESIGN_NAME": "user_project_wrapper", "PDK": "sky130A",
                                    "PDK_ROOT": str(tmp_path / "pdks"), "DIE_AREA": [0, 0, 100, 200], **(config or {})})


def test_chipfoundry_project_carries_what_cf_precheck_reads(cf_tool, tmp_path, monkeypatch):
    record, _, _ = cf_tool
    monkeypatch.setenv("CF_RC", "0")
    source = tmp_path / "project/input/design_src"
    for name in ("verilog/rtl/user_defines.v", "lvs/user_project_wrapper/lvs_config.json",
                 "openlane/user_project_wrapper/config.json", "verilog/gl/block_a.v"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(f"input {name}")
    for name in ("top.nl.v", "top.pnl.v", "a.nl.v", "a.pnl.v", "b.nl.v"):
        (tmp_path / name).write_text(name)
    raw = _execute_wrapper(tmp_path, monkeypatch, [0, 0, 100, 200],
        state={"nl": str(tmp_path / "top.nl.v"), "pnl": str(tmp_path / "top.pnl.v")},
        config={"MACROS": {"block_a": {"nl": [str(tmp_path / "a.nl.v")], "pnl": [str(tmp_path / "a.pnl.v")]},
                           "block_b": {"nl": str(tmp_path / "b.nl.v")}}})
    assert json.loads(record.read_text())["text"] == {
        "verilog/rtl/user_defines.v": "input verilog/rtl/user_defines.v",
        "lvs/user_project_wrapper/lvs_config.json": "input lvs/user_project_wrapper/lvs_config.json",
        "openlane/user_project_wrapper/config.json": "input openlane/user_project_wrapper/config.json",
        "verilog/gl/user_project_wrapper.v": "top.pnl.v",
        "verilog/gl/block_a.v": "a.pnl.v", "verilog/gl/block_b.v": "b.nl.v"}
    assert engine.evaluate(engine.ToolResult(**raw), []) == "PASS"


def test_chipfoundry_leaves_a_missing_input_to_cf_precheck(cf_tool, tmp_path, monkeypatch):
    record, _, _ = cf_tool
    raw = _execute_wrapper(tmp_path, monkeypatch, [0, 0, 100, 200])
    seen = json.loads(record.read_text())
    assert seen["gds"] == ["user_project_wrapper.gds"] and seen["text"] == {}
    assert engine.evaluate(engine.ToolResult(**raw), []) == "FAIL"


@pytest.mark.parametrize("die, measured, expected", [
    ([0, 0, 100, 200], [-10, -20, 110, 220], "PASS"),   # the shuttle's own ring, outside its die
    ([0, 0, 100, 200], [-11, -20, 110, 220], "FAIL"),   # past that ring
    ([0, 0, 100, 200], [0, 0, 100, 200], "FAIL"),       # that ring is missing
    ([0, 0, 100, 201], [-10, -20, 110, 220], "FAIL"),   # a die the shuttle does not offer
])
def test_wrapper_extent_is_the_golden_wrapper_of_its_shuttle(cf_tool, tmp_path, monkeypatch, die, measured, expected):
    import klayout.db as kdb
    monkeypatch.setenv("CF_RC", "0")
    golden = kdb.Layout()
    cell = golden.create_cell("user_project_wrapper")
    cell.shapes(golden.layer(235, 4)).insert(kdb.DBox(0, 0, 100, 200))
    cell.shapes(golden.layer(72, 20)).insert(kdb.DBox(-10, -20, 110, 220))
    (tmp_path / "caravel/gds").mkdir()
    golden.write(str(tmp_path / "caravel/gds/user_project_wrapper_empty.gds"))
    raw = _execute_wrapper(tmp_path, monkeypatch, measured, config={"DIE_AREA": die})
    size = next(check for check in raw["native_steps"][0]["checks"] if check["check"] == "die_origin_and_size")
    assert size["status"] == expected, size["detail"]["evidence"]
    assert engine.evaluate(engine.ToolResult(**raw), []) == expected


@pytest.mark.parametrize("origin, expected", [
    ([0, 0], "PASS"), ([55, 0], "FAIL"), ([0, 66], "FAIL"),
])
def test_wrapper_ring_preserves_die_origin(origin, expected):
    import general_precheck as precheck

    ring = [-10, -20, 110, 220]
    geom = dict(bbox_um=ring, dbu_um=0.001, bbox_complete=True, width_um=120, height_um=240)
    ev = precheck.StepEvidence("size", "size", 0, "KLayout", "NOT_DETERMINED", "original contract")
    precheck._step_size(ev, geom, precheck._decl.DELIVERABLE_DIE, origin,
                        [0, 0, 100, 200], finished_frame=ring)
    assert ev.verdict == expected, ev.evidence


@pytest.mark.parametrize("boundary", [None, (0, 0, 100, 201), (0, 0, 100, 200)])
def test_wrapper_frame_requires_die_boundary(monkeypatch, tmp_path, boundary):
    from types import SimpleNamespace
    from unittest.mock import Mock

    die = (0, 0, 100, 200)
    layout = Mock()
    cell = layout.top_cell.return_value
    cell.dbbox.return_value = SimpleNamespace(left=-10, bottom=-20, right=110, top=220)
    layers = {(72, 20): die}  # A metal extent coincides with the declared die.
    if boundary:
        layers[235, 4] = boundary
    layout.layer_indexes.return_value = list(layers)
    layout.find_layer.side_effect = lambda *key: key if key in layers else None
    cell.dbbox_per_layer.side_effect = layers.__getitem__
    db = SimpleNamespace(Layout=lambda: layout, DBox=lambda *coords: coords)
    monkeypatch.setitem(sys.modules, "klayout", SimpleNamespace(db=db))
    monkeypatch.setitem(sys.modules, "klayout.db", db)
    monkeypatch.setenv("GOLDEN_CARAVEL", str(tmp_path))
    frame = native.wrapper_frame("chipfoundry", "user_project_wrapper", die)
    assert (frame is not None) == (boundary == die)
