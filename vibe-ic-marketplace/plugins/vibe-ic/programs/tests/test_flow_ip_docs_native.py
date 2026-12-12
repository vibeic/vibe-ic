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
