from pathlib import Path
import sys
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
