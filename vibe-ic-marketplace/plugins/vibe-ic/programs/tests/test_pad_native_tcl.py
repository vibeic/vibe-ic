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
