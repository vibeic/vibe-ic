import json

import pytest

import floorplan_contract as contract


def _config(project, notes_length):
    path = project / 'input/board.json'
    path.parent.mkdir()
    path.write_text(json.dumps({
        'notes': 'x' * notes_length,
        'DESIGN_NAME': 'unit', 'FP_SIZING': 'absolute',
        'DIE_AREA': [0, 0, 1200, 800],
        'MAX_FANOUT_CONSTRAINT': 16,
    }))


@pytest.mark.parametrize('notes_length', [0, 5000])
def test_alternately_named_config_retains_declared_floorplan(tmp_path, notes_length):
    _config(tmp_path, notes_length)
    result = contract.extract_floorplan_contract(tmp_path, top_module='unit')
    assert result['die_area_budget_um'] == '1200x800'
    assert result['die_area_source'] == 'input/board.json'


@pytest.mark.parametrize('notes_length', [0, 5000])
def test_alternately_named_config_retains_declared_fanout(tmp_path, notes_length):
    _config(tmp_path, notes_length)
    result = contract.declared_drv_limits(tmp_path)
    assert result['max_fanout'] == 16
    assert result['max_fanout_source'] == 'input/board.json:MAX_FANOUT_CONSTRAINT'
