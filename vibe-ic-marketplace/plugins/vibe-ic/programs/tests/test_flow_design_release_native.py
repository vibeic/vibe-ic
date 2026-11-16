import json

import pytest

pytest.importorskip('librelane')
from librelane.state import State, DesignFormat

import flow_engine as engine
import flow_native_adapters as adapters
from test_flow_ip_docs_native import native_release


@pytest.mark.parametrize('change,expected', [
    ('none', 'PASS'), ('wrong_top', 'FAIL'), ('hollow', 'FAIL'),
    ('missing_gds', 'NOT_MEASURED'), ('missing_netlist', 'NOT_MEASURED')])
def test_design_release_runs_actual_programs_without_approval_or_seals(
        tmp_path, monkeypatch, change, expected):
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    if change == 'wrong_top':
        config['DESIGN_NAME'] = 'different_top'
    elif change == 'hollow':
        import klayout.db as k
        k.Layout().write(str(state.get('gds')))
    elif change == 'missing_gds':
        state = State(state, overrides={DesignFormat.GDS: None})
    elif change == 'missing_netlist':
        state = State(state, overrides={DesignFormat.NETLIST: None})
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
    assert engine.evaluate(result, measurements) == expected, result
    if change == 'none':
        assert result.metrics['release_document_count'] == 4
        assert [item['name'] for item in result.native_steps] == [
            'foundry_handoff_pack_gen', 'tapeout_checklist_gen', 'foundry_handoff_package_check']
        package = project / row['tool']['destination']
        assert not (project / 'input/release_approval.json').exists()
        assert not (package / 'release_manifest.json').exists()
        assert not (package / 'SHA256SUMS').exists()
        mask = json.loads((package / 'mask_spec.json').read_text())
        assert mask['design_top'] == name


def test_only_foundry_handoff_router_window_reaches_design_release(tmp_path):
    table = engine.read_json(engine.TABLE)
    for target, end in [('gds', '37'), ('shippable_gds', '37.5ic'), ('foundry_handoff', '38')]:
        route = {'delivery_target': target, 'entry_step': table['steps'][0]['name'], 'verify_through': end}
        features = engine.design_features(tmp_path, route, table)
        selected = engine.select_steps(table, route, features, None, None)
        assert ('design_release' in [row['name'] for row in selected]) == (target == 'foundry_handoff')


def test_design_release_exports_missing_lef_with_native_step(tmp_path, monkeypatch):
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    lef = state.get(DesignFormat.LEF)
    state = State(state, overrides={DesignFormat.LEF: None})
    calls = []

    from librelane.steps import Step
    native_get = Step.factory.get

    class Export:
        def __init__(self, config, state_in):
            from librelane.config import Config
            assert isinstance(config, Config)
            self.state = state_in

        def start(self, **kwargs):
            calls.append('Magic.WriteLEF')
            return State(self.state, overrides={DesignFormat.LEF: lef})

    monkeypatch.setattr(Step.factory, 'get', lambda name: Export if name == 'Magic.WriteLEF' else native_get(name))
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    assert calls == ['Magic.WriteLEF']
    assert result.exit_code == 0, result
    assert (project / row['tool']['destination'] / (name + '.lef')).is_file()


@pytest.mark.parametrize('new_destination', [False, True])
def test_retained_native_metrics_survive_release_json_outputs(tmp_path, monkeypatch, new_destination):
    from decimal import Decimal
    from pathlib import Path
    import foundry_handoff_pack_gen as generator

    project, name, state, _ = native_release(tmp_path, monkeypatch)
    retained = json.loads((Path(__file__).parent / 'fixtures' /
        'foundry_handoff_retained_native_metrics.json').read_text())
    native = State.loads(json.dumps({'metrics': retained['metrics']}))
    assert isinstance(native.metrics['design__die__area'], Decimal)
    assert isinstance(native.metrics['design__core__area'], Decimal)
    destination = project / 'release' if new_destination else project / 'phase3/stage4/foundry_handoff'
    args = [str(project), '--gds', str(state.get('gds')), '--top', name,
        '--json', 'selected_mask.json']
    if new_destination:
        args.extend(['--out-dir', str(destination)])
    assert generator.main(args, native_config={'PDK': 'gf180mcuD', 'LIB': {}},
        native_metrics=dict(native.metrics)) == 0
    expected = {'cell_count': retained['metrics']['design__instance__count'],
        'die_area_um2': retained['metrics']['design__die__area'],
        'core_area_um2': retained['metrics']['design__core__area']}
    mask_path = destination / 'mask_spec.json'
    selected = (destination if new_destination else project) / 'selected_mask.json'
    assert selected.read_bytes() == mask_path.read_bytes()
    mask = json.loads(mask_path.read_text(), parse_int=Decimal, parse_float=Decimal)
    for field, value in expected.items():
        assert mask[field] == value
    audit_path = destination / 'archive/project/reports/phase3/foundry_handoff_audit.json'
    audit = json.loads(audit_path.read_text(), parse_int=Decimal, parse_float=Decimal)
    for field, value in expected.items():
        assert audit['design_facts'][field] == value
    if not new_destination:
        assert (project / 'reports/phase3/foundry_handoff_audit.json').read_bytes() == audit_path.read_bytes()
