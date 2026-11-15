from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _pad_ring as pads


def test_pad_declarations_follow_active_tcl_branch(tmp_path):
    config = tmp_path / 'config.tcl'
    config.write_text('set ::env(PAD_CORNER) "active"\n'
                      'if {0} {\nset ::env(PAD_CORNER) "inactive"\n}\n')
    declarations = pads.PdkDeclarations([config])
    assert declarations.values['PAD_CORNER'] == 'active'
    assert declarations.sources['PAD_CORNER'] == f'{config}:1'


def test_pad_declarations_use_native_tcl_substitution(tmp_path):
    config = tmp_path / 'config.tcl'
    config.write_text('set stem native\nset ::env(PAD_CORNER) "${stem}__corner"\n')
    declarations = pads.PdkDeclarations([config])
    assert declarations.values['PAD_CORNER'] == 'native__corner'
    assert declarations.sources['PAD_CORNER'] == f'{config}:2'


def test_pdk_evaluation_preserves_the_callers_process_environment(tmp_path, monkeypatch):
    import os
    import subprocess
    config = tmp_path / 'config.tcl'
    config.write_text('set ::env(PAD_CORNER) "native"\n')
    monkeypatch.setenv('PAD_CONFIG_ENV_CONTROL', 'retained')
    pads.PdkDeclarations([config])
    output = subprocess.check_output([
        sys.executable, '-c',
        'import os; print(os.environ.get("PAD_CONFIG_ENV_CONTROL"))'], text=True)
    assert output.strip() == 'retained'


def test_native_pdk_selection_excludes_unselected_io_config(tmp_path):
    flow = tmp_path / 'pdk' / 'proc' / 'libs.tech' / 'native'
    selected = flow / 'selected_io' / 'config.tcl'
    optional = flow / 'optional_io' / 'config.tcl'
    selected.parent.mkdir(parents=True)
    optional.parent.mkdir()
    (flow / 'config.tcl').write_text('set ::env(PAD_CELL_LIBRARY) selected_io\n')
    selected.write_text('set ::env(PAD_CORNER) selected\n')
    optional.write_text('error "unselected model absent"\n')
    assert pads.discover_io_library_configs(str(tmp_path / 'pdk'), 'proc') == [selected]


def test_failed_native_config_cannot_adopt_its_partial_assignments(tmp_path):
    import pytest
    config = tmp_path / 'config.tcl'
    config.write_text('set ::env(PAD_CORNER) "partial"\nerror "model absent"\n')
    with pytest.raises(pads.AssignmentError, match='model absent'):
        pads.PdkDeclarations([config])


def test_assignment_cli_uses_the_native_tcl_runtime_when_host_lacks_it(tmp_path, monkeypatch):
    import importlib.util
    import json
    import pytest
    if importlib.util.find_spec('tkinter') is not None:
        pytest.skip('requires host without the native Tcl Python binding')
    import pad_assignment_gen
    import test_io_pad_chip_top_gen as fixtures
    project = fixtures._project(tmp_path)
    root = tmp_path / 'pdk'
    cfg = root / 'testpdk' / 'libs.tech' / 'native' / 'fixture_io' / 'config.tcl'
    cfg.parent.mkdir(parents=True)
    cfg.write_text('set ::env(PAD_SITE_NAME) "native_site"\n')
    report = project / 'report.json'
    pad_assignment_gen.main([str(project), '--pdk-root', str(root), '--pdk', 'testpdk', '--json', str(report)])
    result = json.loads(report.read_text())
    assert str(cfg) in result['provenance']['PAD_SITE_NAME']


def test_explicit_pad_library_selector_reaches_native_discovery(tmp_path):
    flow = tmp_path / 'pdk' / 'proc' / 'libs.tech' / 'native'
    first = flow / 'first_io' / 'config.tcl'
    selected = flow / 'selected_io' / 'config.tcl'
    first.parent.mkdir(parents=True)
    selected.parent.mkdir()
    first.write_text('set ::env(PAD_CORNER) first\n')
    selected.write_text('set ::env(PAD_CORNER) selected\n')
    (flow / 'config.tcl').write_text(
        'if {![info exists ::env(PAD_CELL_LIBRARY)]} {set ::env(PAD_CELL_LIBRARY) first_io}\n')
    found = pads.discover_io_library_configs(
        str(tmp_path / 'pdk'), 'proc', context={'PAD_CELL_LIBRARY': 'selected_io'})
    assert found == [selected]


def test_project_outputs_are_not_reported_as_pdk_declarations(tmp_path):
    config = tmp_path / 'config.tcl'
    config.write_text('# no PDK declarations\n')
    result = pads.pad_config(config, {'PAD_CORNER': 'project_value'})
    assert 'PAD_CORNER' not in result['values']


def test_native_unset_removes_declarations_and_timing_rows(tmp_path):
    config = tmp_path / 'config.tcl'
    config.write_text('set ::env(PAD_CORNER) old\n'
                      'unset ::env(PAD_CORNER)\n'
                      'dict set ::env(PAD_LIBS) old old.lib\n'
                      'dict unset ::env(PAD_LIBS) old\n')
    result = pads.pad_config(config)
    assert 'PAD_CORNER' not in result['values']
    assert result['rosters'] == []


def test_native_array_recreation_retains_new_assignment_provenance(tmp_path):
    config = tmp_path / 'config.tcl'
    config.write_text('set ::env(PAD_CORNER) old\narray unset ::env\n'
                      'set ::env(PAD_CORNER) final\n')
    result = pads.pad_config(config)
    assert result['values']['PAD_CORNER'] == ('final', 3)


def test_selected_pad_config_retains_pdk_and_cell_library_context(tmp_path):
    flow = tmp_path / 'pdk' / 'proc' / 'libs.tech' / 'librelane'
    pad = flow / 'selected_io' / 'config.tcl'
    cell = flow / 'core' / 'config.tcl'
    pad.parent.mkdir(parents=True)
    cell.parent.mkdir()
    (flow / 'config.tcl').write_text(
        'set ::env(PAD_CELL_LIBRARY) selected_io\n'
        'set ::env(STD_CELL_LIBRARY) core\nset ::env(IO_HEIGHT) 200\n')
    cell.write_text('set ::env(DEFAULT_FILLER) filler\n')
    pad.write_text('set ::env(PAD_SITE_NAME) "site_$::env(IO_HEIGHT)"\n'
                   'set ::env(PAD_FILLERS) "$::env(DEFAULT_FILLER)"\n')
    result = pads.PdkDeclarations([pad])
    assert result.values['PAD_SITE_NAME'] == 'site_200'
    assert result.values['PAD_FILLERS'] == ['filler']
    assert result.sources['PAD_FILLERS'] == f'{pad}:2'


def test_native_root_selection_does_not_require_an_io_directory_token(tmp_path):
    flow = tmp_path / 'pdk' / 'proc' / 'libs.tech' / 'librelane'
    selected = flow / 'custompads' / 'config.tcl'
    selected.parent.mkdir(parents=True)
    selected.write_text('set ::env(PAD_CORNER) corner\n')
    (flow / 'config.tcl').write_text('set ::env(PAD_CELL_LIBRARY) custompads\n')
    assert pads.discover_io_library_configs(str(tmp_path / 'pdk'), 'proc') == [selected]


@pytest.mark.parametrize("variable", ["PAD_PLACE_IO_TERMINALS", "PAD_FILLERS"])
def test_assignment_cli_reports_invalid_native_lists(tmp_path, variable):
    import json
    import subprocess
    import test_io_pad_chip_top_gen as fixtures

    project = fixtures._project(tmp_path)
    root = tmp_path / "pdk"
    config = root / "testpdk" / "libs.tech" / "native" / "fixture_io" / "config.tcl"
    config.parent.mkdir(parents=True)
    config.write_text('set ::env(' + variable + ') "\\{"\n')
    report = project / "report.json"
    process = subprocess.run(
        [sys.executable, str(Path(pads.__file__).with_name("pad_assignment_gen.py")),
         str(project), "--pdk-root", str(root), "--pdk", "testpdk", "--json", str(report)],
        capture_output=True, text=True)

    assert process.returncode == 1, process.stdout + process.stderr
    assert report.is_file(), process.stdout + process.stderr
    result = json.loads(report.read_text())
    assert result["verdict"] == "REFUSE"
    assert "native Tcl could not read" in result["reason"]
    assert "unmatched open brace in list" in result["reason"]
    with pytest.raises(pads.AssignmentError) as error:
        pads.pad_config(config)
    assert error.value.rule == "PAD_CONFIG_MALFORMED"
