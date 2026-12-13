from pathlib import Path

import pytest

pytest.importorskip('librelane')

import _release_kit as kit_fixture
from _release_docs_contract import IP_DOCS, MANIFEST_NAME, doc_dir
import flow_native_adapters as adapters
import flow_engine as engine
import ip_release_docs_gen as generator
import release_docs_check as checker


from librelane.state import State


def native_release(tmp_path, monkeypatch):
    monkeypatch.setattr(kit_fixture, '_write_current_kit', lambda *args: None)
    project = kit_fixture.build_project(tmp_path / 'project', packages=(kit_fixture.SUBJECT,))
    name = kit_fixture.SUBJECT
    source = project / 'phase3/stage4/hardmacro'
    state = {key: str(source / (name + extension)) for key, extension in
                           {'lef': '.lef', 'gds': '.gds', 'nl': '.v'}.items()}
    state['lib'] = {'nominal': str(source / (name + '.lib'))}
    tool = {'adapter': 'ip_release_docs', 'destination': 'phase3/stage4/exported',
            'formats': {'lef': '.lef', 'lib': '.lib', 'gds': '.gds', 'nl': '.v'}}
    return project, name, State.load(state), tool


def test_current_views_produce_documents_without_old_records(tmp_path, monkeypatch):
    project, name, state, tool = native_release(tmp_path, monkeypatch)

    def obsolete(*args, **kwargs):
        raise AssertionError('Release documents do not require tree or digest records.')

    monkeypatch.setattr(generator, 'tree_sha', obsolete, raising=False)
    monkeypatch.setattr(generator, 'sha256_of', obsolete, raising=False)
    result = adapters.execute(project, project / 'step', tool,
        {'delivery_target': 'ip_hardmacro'}, state=state,
        config={'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal'})
    assert result['ran'], result
    assert result['exit_code'] == 0, result
    assert engine.evaluate(engine.ToolResult(**result), []) == 'PASS', result
    documents = project / doc_dir('ip') / name
    for spec in IP_DOCS:
        if spec.requirement == 'required':
            assert (documents / spec.filename).is_file()
    assert not (documents / MANIFEST_NAME).exists()
    assert result['metrics']['release_document_errors'] == 0
    assert result['metrics']['release_documents'] >= 6
    views = {extension: project / tool['destination'] / (name + extension)
             for extension in tool['formats'].values()}
    views['.v'].write_text(views['.v'].read_text().replace('output wire dout',
                                                       'output wire extra, output wire dout'))
    findings, _ = checker.check_release(project, 'ip', documents, name, ip_views=views)
    assert 'PIN_COUNT_DISAGREES_WITH_NETLIST' in {finding.rule for finding in findings}


@pytest.mark.parametrize("case, expected, pins", [
    ("only_other", "FAIL", "NOT_MEASURED"),
    ("selected_second", "PASS", 3),
    ("other_extra_pin", "PASS", 3),
    ("sibling_redefined", "FAIL", 3),
    ("selected_extra_pin", "FAIL", 4),
    ("duplicate_short_first", "FAIL", "NOT_MEASURED"),
    ("duplicate_short_last", "FAIL", "NOT_MEASURED"),
    ("duplicate_identical", "FAIL", "NOT_MEASURED"),
])
def test_native_docs_use_selected_liberty_cell(tmp_path, monkeypatch, case, expected, pins):
    import time

    project, name, _, _ = native_release(tmp_path, monkeypatch)
    row = engine.read_json(engine.TABLE)["steps"][106]
    tool = row["tool"]
    source = (project / tool["destination"]).rename(tmp_path / "native")
    paths = {key: str(source / (name + ext)) for key, ext in tool["formats"].items()}
    library = Path(paths["lib"])
    text = library.read_text()
    start = text.index("  cell (")
    selected = text[start:text.rindex("}")]
    other = selected.replace(f"cell ({name})", f"cell ({kit_fixture.CONTROL})")
    extra = "pin (extra) { direction : input ; }\n    pin (clk)"
    if case == "only_other":
        selected = ""
    elif case == "other_extra_pin":
        other = other.replace("pin (clk)", extra)
        selected = selected.replace(f"cell ({name})", f'cell ("{name}")')
    elif case == "selected_extra_pin":
        selected = selected.replace("pin (clk)", extra)
    elif case == "sibling_redefined":
        selected += other
    elif case.startswith("duplicate_"):
        other = selected
        short = "".join(line for line in selected.splitlines(True) if "pin (rst_n)" not in line)
        if case == "duplicate_short_first":
            other = short
        elif case == "duplicate_short_last":
            selected = short
    library.write_text(text[:start] + other + selected + "}\n")

    paths["lib"] = {"nominal": str(library)}
    state = State.load(paths)
    config = {"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"}
    step = project / "steps" / row["name"]
    started = time.perf_counter()
    native = engine.ToolResult(**adapters.execute(project, step, tool,
        {"delivery_target": "ip_hardmacro"}, state=state, config=config))
    result = engine.finish_step(project, row, tool, native, config, {"ip": True, "hard_ip": True},
                                elapsed=time.perf_counter() - started, state=state)
    assert (project / tool["destination"] / library.name).read_bytes() == library.read_bytes()
    assert result["metrics"][0]["status"] == "PASS"
    assert result["status"] == expected, result
    if expected == "FAIL":
        path = next(Path(p) for p in native.reports if Path(p).name == "ip_release_docs.json")
        report = engine.read_json(path)
        conflicts = [f["message"] for f in report["integration"]["findings"]
                     if f["rule"] == "IP_VIEW_CONFLICT" and f["severity"] == "ERROR"]
        if case == "only_other":
            assert "IP_SUPPLY_IDENTITY_MISMATCH" in {f["rule"] for f in report["findings"]}
        elif case == "sibling_redefined":
            assert len(conflicts) == 1
            assert f"Liberty cell `{kit_fixture.CONTROL}` is defined more than once" in conflicts[0]
        elif case.startswith("duplicate_"):
            assert any(name in message and "defined more than once" in message for message in conflicts)
            if case != "duplicate_identical":
                assert any("rst_n" in message for message in conflicts)
            else:
                assert not any("LEF vs Liberty" in message for message in conflicts)
        else:
            assert any(f["rule"] == "IP_VIEW_CONFLICT" and "extra" in f["message"]
                       for f in report["integration"]["findings"])
    documents = project / doc_dir("ip") / name
    cell = "NOT_MEASURED" if case == "only_other" or case.startswith("duplicate_") else name
    for filename in ("IP_DATASHEET.md", "IP_INTEGRATION_GUIDE.md"):
        assert f"| Liberty cell name | {cell} |" in (documents / filename).read_text()
    assert f"| Timed signal pins | {pins} |" in (documents / "IP_DATASHEET.md").read_text()


@pytest.mark.parametrize('supply_metadata', ['missing', 'wrong_ground'])
def test_export_uses_existing_def_supply_writer_without_overriding_explicit_polarity(
        tmp_path, monkeypatch, supply_metadata):
    import re

    project, name, state, tool = native_release(tmp_path, monkeypatch)
    library = project / 'phase3/stage4/hardmacro' / (name + '.lib')
    text = library.read_text()
    if supply_metadata == 'missing':
        text = re.sub(r'\s*pg_pin\s*\([^)]+\)\s*\{[^}]*\}', '', text)
    else:
        text = text.replace('pg_type : primary_ground', 'pg_type : primary_power')
    library.write_text(text)
    routed = project / 'routed.def'
    routed.write_text('''VERSION 5.8 ;
DESIGN block_a ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 120000 80000 ) ;
PINS 2 ;
- VPWR + NET VPWR + DIRECTION INOUT + USE POWER + LAYER met4 ( 0 0 ) ( 100 100 ) + PLACED ( 0 0 ) N ;
- VGND + NET VGND + DIRECTION INOUT + USE GROUND + LAYER met4 ( 0 0 ) ( 100 100 ) + PLACED ( 0 0 ) N ;
END PINS
END DESIGN
''')
    raw = state.to_raw_dict()
    raw['def'] = str(routed)
    result = adapters.execute(project, project / 'step', tool,
        {'delivery_target': 'ip_hardmacro'}, state=State.load(raw),
        config={'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal'})
    expected = 'PASS' if supply_metadata == 'missing' else 'FAIL'
    assert engine.evaluate(engine.ToolResult(**result), []) == expected, result
    if supply_metadata == 'missing':
        exported = (project / tool['destination'] / (name + '.lib')).read_text()
        assert 'pg_pin (VPWR) { pg_type : primary_power' in exported
        assert 'pg_pin (VGND) { pg_type : primary_ground' in exported
    else:
        assert result['metrics']['release_document_errors'] > 0


def test_missing_current_view_does_not_document_retained_export(tmp_path, monkeypatch):
    from librelane.state import DesignFormat

    project, name, state, tool = native_release(tmp_path, monkeypatch)
    retained = project / tool['destination'] / (name + '.v')
    retained.parent.mkdir(parents=True, exist_ok=True)
    retained.write_text('module retained; endmodule\n')
    state = State(state, overrides={DesignFormat.NETLIST: None})
    result = adapters.execute(project, project / 'step', tool,
        {'delivery_target': 'ip_hardmacro'}, state=state,
        config={'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal'})
    assert engine.evaluate(engine.ToolResult(**result), []) == 'NOT_MEASURED'
    assert not (project / doc_dir('ip') / name).exists()
    assert retained.read_text() == 'module retained; endmodule\n'


def test_zero_byte_gds_does_not_release_an_ip_kit(tmp_path, monkeypatch):
    project, name, state, tool = native_release(tmp_path, monkeypatch)
    Path(state.get("gds")).write_bytes(b"")
    result = adapters.execute(project, project / "step", tool,
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    row = engine.read_json(engine.TABLE)["steps"][106]
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    assert engine.evaluate(engine.ToolResult(**result), checks) == "NOT_MEASURED"
    assert not (project / doc_dir("ip") / name).exists()


def test_truncated_gds_does_not_release_an_ip_kit(tmp_path, monkeypatch):
    project, name, state, tool = native_release(tmp_path, monkeypatch)
    gds = Path(state.get("gds"))
    gds.write_bytes(gds.read_bytes()[:23])
    result = adapters.execute(project, project / "step", tool,
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    row = engine.read_json(engine.TABLE)["steps"][106]
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    assert engine.evaluate(engine.ToolResult(**result), checks) == "NOT_MEASURED"
    assert not (project / doc_dir("ip") / name).exists()


@pytest.mark.parametrize("case", [
    "empty_netlist", "unfinished_lef", "commented_lef", "compact_lef", "no_cells", "empty_cell",
])
def test_native_export_checks_view_contents(tmp_path, monkeypatch, case):
    from klayout.db import Layout

    project, name, state, tool = native_release(tmp_path, monkeypatch)
    if case == "empty_netlist":
        Path(state.get("nl")).write_bytes(b"")
    elif case.endswith("_lef"):
        lef = Path(state.get("lef"))
        end = f"END {name}"
        text = lef.read_text()
        if case == "unfinished_lef":
            lef.write_text(text.split(end)[0])
        elif case == "commented_lef":
            lef.write_text(text.replace(end, end + " # end macro"))
        else:
            lef.write_text(text.replace(end + "\nEND LIBRARY", end + " END LIBRARY"))
    else:
        layout = Layout()
        if case == "empty_cell":
            layout.create_cell(name)
        layout.write(str(state.get("gds")))

    result = adapters.execute(project, project / "step", tool,
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    row = engine.read_json(engine.TABLE)["steps"][106]
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    expected = "PASS" if case in ("commented_lef", "compact_lef") else "NOT_MEASURED"
    assert engine.evaluate(engine.ToolResult(**result), checks) == expected, result
    assert checks[0]["status"] == expected
    assert (project / doc_dir("ip") / name).exists() == (expected == "PASS")


@pytest.mark.parametrize("case", ["only_other", "empty_with_other", "hierarchy_with_other"])
def test_native_export_uses_the_selected_gds_top(tmp_path, monkeypatch, case):
    from klayout.db import CellInstArray, Layout, Trans

    project, name, state, tool = native_release(tmp_path, monkeypatch)
    gds = Path(state.get("gds"))
    gds.write_bytes(kit_fixture.build_gds("other"))
    layout = Layout()
    layout.read(str(gds))
    if case != "only_other":
        top = layout.create_cell(name)
        if case == "hierarchy_with_other":
            top.insert(CellInstArray(layout.cell("other").cell_index(), Trans()))
            layout.create_cell("extra")
        layout.write(str(gds))

    result = adapters.execute(project, project / "step", tool,
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    row = engine.read_json(engine.TABLE)["steps"][106]
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    expected = "PASS" if case == "hierarchy_with_other" else "NOT_MEASURED"
    assert engine.evaluate(engine.ToolResult(**result), checks) == expected, result
    assert checks[0]["status"] == expected
    assert (project / doc_dir("ip") / name).exists() == (expected == "PASS")


@pytest.mark.parametrize("case", ["pin", "pin_header", "other", "extra_pin"])
@pytest.mark.parametrize("complete", [False, True])
def test_export_needs_the_selected_macro_end(tmp_path, monkeypatch, case, complete):
    if case in ("pin", "pin_header"):
        monkeypatch.setattr(kit_fixture, "SUBJECT", "VGND")  # Last pin in the kit.
    _, name, state, _ = native_release(tmp_path / "inputs", monkeypatch)
    project = kit_fixture.build_project(tmp_path / "project", packages=())
    lef = Path(state.get("lef"))
    text = lef.read_text()
    if case == "pin_header":
        text = text.replace(f"MACRO {name}\n", f"MACRO {name} # supply block\n")
    elif case == "other":
        sibling = text[text.index("MACRO "):text.index("END LIBRARY")].replace(name, "sibling")
        text = text.replace(f"MACRO {name}", sibling + f"MACRO {name}")
    elif case == "extra_pin":
        pin = text[text.index("  PIN dout"):text.index("  PIN VPWR")].replace("dout", name)
        text = text.replace("  OBS", pin + "  OBS")
    if not complete:
        text = text.rsplit(f"END {name}", 1)[0] if case == "other" else text.split("  OBS")[0]
    lef.write_text(text)

    row = engine.read_json(engine.TABLE)["steps"][106]
    result = adapters.execute(project, project / "step", row["tool"],
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    # A complete macro exposes any extra signal absent from the other views.
    expected = "NOT_MEASURED"
    if complete:
        expected = "FAIL" if case == "extra_pin" else "PASS"
    assert engine.evaluate(engine.ToolResult(**result), checks) == expected, result
    assert checks[0]["status"] == ("PASS" if complete else "NOT_MEASURED")
    assert (project / doc_dir("ip") / name).exists() == complete
    if complete and case == "extra_pin":
        assert result["metrics"]["ip_integration_errors"] > 0


def test_docs_count_original_pins_in_the_selected_lef_macro(tmp_path, monkeypatch):
    monkeypatch.setattr(kit_fixture, "SUBJECT", "clk")
    _, name, state, _ = native_release(tmp_path / "inputs", monkeypatch)
    project = kit_fixture.build_project(tmp_path / "project", packages=())
    lef = Path(state.get("lef"))
    text = lef.read_text()
    sibling = kit_fixture.LEF.format(name="sibling")
    sibling = sibling[sibling.index("MACRO "):sibling.index("END LIBRARY")]
    sibling = sibling.replace("120.000 BY 80.000", "150.000 BY 85.000").replace("INPUT", "OUTPUT")
    duplicate = text[text.index("  PIN dout"):text.index("  PIN VPWR")]
    text = text.replace("  OBS", duplicate + "  OBS")
    lef.write_text(text.replace(f"MACRO {name}", sibling + f"MACRO {name} # selected"))

    row = engine.read_json(engine.TABLE)["steps"][106]
    result = adapters.execute(project, project / "step", row["tool"],
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    assert engine.evaluate(engine.ToolResult(**result), checks) == "FAIL", result
    assert result["metrics"]["release_document_errors"] > 0
    sheet = (project / doc_dir("ip") / name / "IP_DATASHEET.md").read_text()
    assert "| Signal pins | 4 |" in sheet
    assert "| dout | output | 2 |" in sheet
    assert "| clk | input | 1 |" in sheet
    assert "| Macro width (um) | 120 |" in sheet
    assert "| Macro height (um) | 80 |" in sheet


def test_selected_lef_keeps_hash_in_names_after_a_named_end(tmp_path, monkeypatch):
    _, name, state, _ = native_release(tmp_path / "inputs", monkeypatch)
    project = kit_fixture.build_project(tmp_path / "project", packages=())
    lef = Path(state.get("lef"))
    text = lef.read_text()
    macro = text[text.index("MACRO "):text.index("END LIBRARY")]
    old = macro.replace(name, name + "#old").replace("120.000", "150.000")
    target = macro.replace("dout", "dout#aux").replace(f"MACRO {name}", f"MACRO {name} # target")
    lef.write_text(text.replace(macro, old + macro.replace(name, "end") + target))

    row = engine.read_json(engine.TABLE)["steps"][106]
    result = adapters.execute(project, project / "step", row["tool"],
        {"delivery_target": "ip_hardmacro"}, state=state,
        config={"DESIGN_NAME": name, "DEFAULT_CORNER": "nominal"})
    checks = engine.measure(row["checks"], result["metrics"], {}, {"ip": True}, project)
    assert engine.evaluate(engine.ToolResult(**result), checks) == "FAIL", result
    assert result["metrics"]["ip_integration_errors"] > 0
    sheet = (project / doc_dir("ip") / name / "IP_DATASHEET.md").read_text()
    assert "| dout#aux | output | 1 |" in sheet
    assert "| Macro width (um) | 120 |" in sheet
