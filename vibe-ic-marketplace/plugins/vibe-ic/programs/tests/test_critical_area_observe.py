"""Critical-area observations do not invent an acceptance bound."""
import json
from pathlib import Path
from types import SimpleNamespace

import critical_area_observe as caa


def test_missing_final_mask_is_named_without_inventing_numbers(tmp_path):
    result = caa.observe({}, {}, tmp_path)
    report = json.loads(Path(result['report']).read_text())
    assert report['state'] == 'NOT_MEASURED'
    assert 'GDS' in report['reason']
    assert report['defect_density'] is None and report['yield_estimate'] is None
    assert result['metrics'] == {}


def test_measured_native_area_is_an_observation_with_no_yield(tmp_path, monkeypatch):
    import _klayout_launch
    import flow_native_adapters
    engine = tmp_path / 'tools'
    engine.mkdir()
    (engine / 'gf180mcu.json').write_text(json.dumps({
        'variants': {'D': {'metals': ['m1', 'm2'], 'cuts': ['contact', 'via']}},
        'layers': {'m1': [1, 0], 'm2': [3, 0], 'via': [2, 0]}}))
    monkeypatch.setattr(_klayout_launch, 'find_engine', lambda sub, name: engine / name)
    gds = tmp_path / 'final.gds'
    gds.write_bytes(b'native-tool-fixture')
    native = {'state': 'OBSERVED', 'layers': [
        {'layer': 'via', 'defect_type': 'via_open', 'state': 'OBSERVED', 'weighted_critical_area_um2': 3.5}],
        'defect_density': None, 'yield_estimate': None}

    def run(self, argv):
        config = Path(next(s.split('=', 1)[1] for s in argv if s.startswith('CAA_CONFIG=')))
        settings = json.loads(config.read_text())
        assert settings['vias'] == [{'name': 'via', 'layer': [2, 0], 'bottom': 'm1', 'top': 'm2'}]
        output = Path(next(s.split('=', 1)[1] for s in argv if s.startswith('CAA_OUT=')))
        output.write_text(json.dumps(native))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(flow_native_adapters.Commands, 'run', run)
    result = caa.observe({'gds': str(gds)}, {'PDK': 'gf180mcuD', 'DESIGN_NAME': 'unit'}, tmp_path)
    assert result['metrics'] == {'critical_area__via__via_open__weighted_um2': 3.5}
    assert result['observation']['state'] == 'OBSERVED'
    assert 'verdict' not in result['observation']
    assert result['observation']['yield_estimate'] is None
