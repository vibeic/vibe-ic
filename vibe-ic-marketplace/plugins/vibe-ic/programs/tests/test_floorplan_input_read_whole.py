"""All provided input can supply the fixed floorplan declaration."""
import json

import floorplan_contract as contract


def test_floorplan_config_larger_than_reader_budget(tmp_path):
    config = tmp_path / 'input/config.json'
    config.parent.mkdir()
    config.write_text(json.dumps({
        'notes': 'x' * 400_100,
        'DESIGN_NAME': 'unit',
        'FP_SIZING': 'absolute',
        'DIE_AREA': [0, 0, 1200, 800],
    }))
    actual = contract.extract_floorplan_contract(tmp_path, top_module='unit')
    assert actual['die_area_budget_um'] == '1200x800'
    assert actual['die_area_um'] == [0, 0, 1200, 800]
    assert actual['die_area_source'] == 'input/config.json'


def test_floorplan_config_after_four_hundred_documents(tmp_path):
    docs = tmp_path / 'input/docs'
    docs.mkdir(parents=True)
    for index in range(400):
        (docs / f'a{index:03d}.md').write_text('Interface documentation.\n')
    config = tmp_path / 'input/openlane/config.json'
    config.parent.mkdir()
    config.write_text(json.dumps({
        'DESIGN_NAME': 'unit', 'FP_SIZING': 'absolute',
        'DIE_AREA': [0, 0, 1200, 800],
    }))
    actual = contract.extract_floorplan_contract(tmp_path, top_module='unit')
    assert actual['die_area_budget_um'] == '1200x800'
    assert actual['die_area_um'] == [0, 0, 1200, 800]
    assert actual['die_area_source'] == 'input/openlane/config.json'
